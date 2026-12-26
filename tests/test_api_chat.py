# -*- coding: utf-8 -*-
"""M2 契约测试：SSE 事件顺序与字段、会话落库（含耗时字段）、健康检查降级。

不依赖真实索引与模型：无索引时验证引导提示；生成链路用 FakeRAG 打桩验证契约。
"""
import json
import os
import sys
import tempfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

_TMP = tempfile.mkdtemp(prefix="njupt_api_")
os.environ.setdefault("NJUPT_DB_PATH", os.path.join(_TMP, "conversations.db"))
os.environ.setdefault("NJUPT_INDEX_DIR", os.path.join(_TMP, "no_index"))
os.environ.setdefault("NJUPT_METRICS_PATH", os.path.join(_TMP, "latency.jsonl"))
os.environ.setdefault("NJUPT_LLM_BACKEND", "local")
os.environ.setdefault("NJUPT_API_CHAIN", "local")
os.environ.setdefault("NJUPT_LOCAL_MODEL_PATH", os.path.join(_TMP, "missing.gguf"))
os.environ.setdefault("NJUPT_API_TOKEN", "")
os.environ.setdefault("NJUPT_METRICS_ENABLED", "1")

from fastapi.testclient import TestClient  # noqa: E402

from app.api.routers import chat as chat_router  # noqa: E402
from app.main import create_app  # noqa: E402
from app.services.answer_cache import AnswerCache  # noqa: E402
from app.services.llm_service import classify_error  # noqa: E402

client = TestClient(create_app())


def _parse_sse(raw: str) -> list[tuple[str, dict]]:
    events = []
    for block in raw.replace("\r\n", "\n").split("\n\n"):
        name, data = None, None
        for line in block.splitlines():
            if line.startswith("event:"):
                name = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data = line.split(":", 1)[1].strip()
        if name and data:
            events.append((name, json.loads(data)))
    return events


def test_health_degraded_without_index():
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "degraded"
    assert body["index_size"] == 0
    assert body["backend"]["mode"] == "local"
    assert body["intent_mode"] in ("rule", "hybrid", "llm")   # P2-4：/health 可查意图路由模式
    assert any(w.startswith("index_missing") for w in body["warnings"])


def test_batch_delete_and_clear_all():
    ids = [client.post("/api/conversations", json={"title": f"批量{i}"}).json()["id"]
           for i in range(3)]
    r = client.post("/api/conversations/batch-delete",
                    json={"ids": [ids[0], ids[1], "conv_不存在"]})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["deleted"] == 2 and body["not_found"] == 1
    assert client.get(f"/api/conversations/{ids[0]}/turns").status_code == 404
    # 空 ids 触发参数校验
    assert client.post("/api/conversations/batch-delete", json={"ids": []}).status_code == 422
    # 清空全部必须显式确认
    assert client.delete("/api/conversations").status_code == 400
    r = client.delete("/api/conversations?confirm=true")
    assert r.status_code == 200 and r.json()["deleted"] >= 1
    assert client.get("/api/conversations").json() == []


def test_conversation_crud():
    created = client.post("/api/conversations", json={"title": "测试会话"}).json()
    cid = created["id"]
    assert cid.startswith("conv_")

    renamed = client.patch(f"/api/conversations/{cid}", json={"title": "改个名"}).json()
    assert renamed["title"] == "改个名"

    listed = client.get("/api/conversations").json()
    assert any(c["id"] == cid for c in listed)

    assert client.get(f"/api/conversations/{cid}/turns").json() == []
    assert client.delete(f"/api/conversations/{cid}").json()["ok"] is True
    assert client.get(f"/api/conversations/{cid}/turns").status_code == 404


def test_chat_stream_without_index_guides_to_admin():
    cid = client.post("/api/conversations", json={"title": "无索引"}).json()["id"]
    # 注意：不能用“校训”等结构化直答问题——school_fact 读 processed 正文，不依赖索引。
    # 这里用必须走检索的问题，验证无索引时的引导提示。
    with client.stream("POST", "/api/chat/stream",
                       json={"question": "图书馆周末开放吗？", "conversation_id": cid}) as resp:
        assert resp.status_code == 200
        raw = "".join(resp.iter_text())
    events = _parse_sse(raw)
    names = [n for n, _ in events]
    assert names[-1] == "done"
    assert "delta" in names and "sources" in names
    done = events[-1][1]
    assert done["insufficient"] is True
    assert done["intent"] == "index_missing"
    assert done["latency"]["total_ms"] > 0

    turns = client.get(f"/api/conversations/{cid}/turns").json()
    assert len(turns) == 1
    assert turns[0]["status"] == "done"
    assert "知识库尚未就绪" in turns[0]["answer"]
    assert turns[0]["elapsed_ms"] is not None


class _FakeRAG:
    async def stream_events(self, question, history=None, top_k=None):
        yield {"event": "stage", "stage": "retrieval"}
        yield {"event": "stage", "stage": "generation"}
        yield {"event": "delta", "text": "南邮"}
        yield {"event": "delta", "text": "校训是厚德"}
        yield {"event": "sources", "sources": [{
            "id": 1, "title": "学校简介", "url": "http://www.njupt.edu.cn/",
            "local_path": "", "is_file": False, "score": 0.91, "category": "学校概况"}]}
        yield {"event": "done", "insufficient": False, "faithful": True,
               "extractive": False, "cached": False, "intent": "factual",
               "backend": "api:bailian:qwen-flash",
               "latency": {"retrieval_ms": 12.0, "first_token_ms": 800.0,
                           "decode_ms": 350.0, "total_ms": 1200.0}}

    async def answer(self, question, history=None, top_k=None):
        return {"answer": "南邮校训是厚德", "sources": [], "latency": {},
                "backend": "api:bailian:qwen-flash", "intent": "factual"}


def test_stream_contract_and_persistence(monkeypatch):
    monkeypatch.setattr(chat_router, "get_rag_service", lambda: _FakeRAG())
    cid = client.post("/api/conversations", json={"title": "契约"}).json()["id"]
    with client.stream("POST", "/api/chat/stream",
                       json={"question": "南邮校训是什么？", "conversation_id": cid}) as resp:
        raw = "".join(resp.iter_text())
    events = _parse_sse(raw)
    names = [n for n, _ in events]
    # 事件顺序：stage(retrieval) → stage(generation) → delta* → sources → done
    assert names[0] == "stage" and events[0][1]["stage"] == "retrieval"
    assert names[1] == "stage" and events[1][1]["stage"] == "generation"
    assert names[-2] == "sources" and names[-1] == "done"
    assert "".join(d["text"] for n, d in events if n == "delta") == "南邮校训是厚德"
    done = events[-1][1]
    assert done["turn_id"].startswith("ctx_")
    assert done["backend"].startswith("api:")
    assert done["latency"]["first_token_ms"] == 800.0

    turns = client.get(f"/api/conversations/{cid}/turns").json()
    assert turns[0]["backend"] == "api:bailian:qwen-flash"
    assert turns[0]["retrieval_ms"] == 12
    assert turns[0]["first_token_ms"] == 800
    assert turns[0]["decode_ms"] == 350
    assert turns[0]["sources"][0]["title"] == "学校简介"


def test_non_stream_chat(monkeypatch):
    monkeypatch.setattr(chat_router, "get_rag_service", lambda: _FakeRAG())
    r = client.post("/api/chat", json={"question": "南邮校训是什么？"})
    assert r.status_code == 200
    body = r.json()
    assert body["answer"] == "南邮校训是厚德"
    assert body["conversation_id"].startswith("conv_")
    assert body["turn_id"].startswith("ctx_")


def test_answer_cache_lru():
    cache = AnswerCache(maxsize=2)
    k1 = cache.make_key("南邮 校训", "v1", "local:x")
    assert cache.get(k1) is None
    cache.put(k1, {"answer": "厚德"})
    assert cache.get(k1)["answer"] == "厚德"
    cache.put(cache.make_key("问题2", "v1", "local:x"), {"answer": "a"})
    cache.put(cache.make_key("问题3", "v1", "local:x"), {"answer": "b"})
    assert cache.get(k1) is None  # LRU 淘汰
    assert cache.stats()["size"] == 2


def test_classify_error_mapping():
    class _E(Exception):
        def __init__(self, msg, status=None):
            super().__init__(msg)
            self.status_code = status

    assert classify_error(_E("Request timed out")) == "TIMEOUT"
    assert classify_error(_E("rate limit exceeded", 429)) == "RATE_LIMIT"
    assert classify_error(_E("insufficient_quota", 400)) == "QUOTA"
    assert classify_error(_E("invalid api key", 401)) == "AUTH"
    assert classify_error(_E("boom")) == "BACKEND_DOWN"


def test_token_auth(monkeypatch):
    import asyncio

    from fastapi import HTTPException

    import app.core.security as sec
    from app.core.settings import get_settings

    secured = get_settings().model_copy(update={"api_token": "s3cret"})
    monkeypatch.setattr(sec, "get_settings", lambda: secured)

    asyncio.run(sec.verify_token("s3cret"))
    try:
        asyncio.run(sec.verify_token(None))
    except HTTPException as exc:
        assert exc.status_code == 401
    else:
        raise AssertionError("未带 token 应返回 401")

