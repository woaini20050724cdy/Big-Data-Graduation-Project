# -*- coding: utf-8 -*-
"""问答路由：``POST /api/chat/stream``（SSE）与 ``POST /api/chat``（非流式）。

持久化顺序：先落 pending 轮（拿到 turn_id/seq）→ 流式产出 → 结束时补齐答案、
来源、分阶段耗时与生效后端；客户端断开（停止按钮）落 ``cancelled``。
"""
from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException
from sse_starlette.sse import EventSourceResponse

from app.api.deps import get_rag_service
from app.core.logging import get_logger, turn_id_var
from app.core.metrics import record_latency
from app.core.security import verify_token
from app.core.settings import get_settings
from app.repositories import conversation as conv_store
from app.schemas.chat import ChatRequest, ChatResponse, LatencyOut, SourceOut

router = APIRouter(prefix="/api/chat", tags=["chat"], dependencies=[Depends(verify_token)])
log = get_logger(__name__)


def _resolve_conversation(req: ChatRequest) -> tuple[str, str, int]:
    settings = get_settings()
    question = req.question.strip()
    if len(question) > settings.max_question_chars:
        raise HTTPException(status_code=400,
                            detail=f"问题长度超过上限 {settings.max_question_chars}")
    if req.conversation_id:
        cid = req.conversation_id
        if conv_store.get_conversation(cid) is None:
            raise HTTPException(status_code=404, detail="会话不存在")
    else:
        cid = conv_store.create_conversation(question[:20] or "新对话")
    turn_id = conv_store.new_context_id()
    seq = conv_store.append_turn(cid, question, turn_id)
    if seq is None:
        raise HTTPException(status_code=409, detail="该会话轮数已达上限，请新建会话")
    return cid, turn_id, seq


def _persist(turn_id: str, cid: str, text: str, sources: list[dict], meta: dict,
             cancelled: bool = False) -> None:
    lat = meta.get("latency") or {}
    conv_store.finish_turn(
        turn_id, text, sources,
        insufficient=meta.get("insufficient", False),
        faithful=meta.get("faithful", True),
        extractive=meta.get("extractive", False),
        elapsed_ms=int(lat.get("total_ms") or 0) or None,
        retrieval_ms=int(lat.get("retrieval_ms") or 0) or None,
        first_token_ms=int(lat.get("first_token_ms") or 0) or None,
        decode_ms=int(lat.get("decode_ms") or 0) or None,
        backend=meta.get("backend") or "",
        intent=meta.get("intent") or None,
        answer_path=meta.get("answer_path") or None,
        gate_passed=meta.get("gate_passed"),
        cancelled=cancelled,
    )
    if meta.get("event") == "error":
        conv_store.fail_turn(turn_id, meta.get("message", "error"))
    record_latency({
        "turn_id": turn_id, "conversation_id": cid,
        "backend": meta.get("backend", ""), "intent": meta.get("intent", ""),
        "cached": meta.get("cached", False), "cancelled": cancelled,
        "insufficient": meta.get("insufficient", False),
        **(lat or {}),
    })


@router.post("/stream")
async def chat_stream(req: ChatRequest):
    cid, turn_id, seq = _resolve_conversation(req)
    history = conv_store.get_history(cid) or None
    rag = get_rag_service()

    async def event_gen():
        turn_id_var.set(turn_id)
        text_parts: list[str] = []
        sources: list[dict] = []
        meta: dict = {}
        try:
            async for ev in rag.stream_events(req.question, history=history, top_k=req.top_k):
                kind = ev["event"]
                if kind == "delta":
                    text_parts.append(ev["text"])
                elif kind == "sources":
                    sources = ev.get("sources") or []
                elif kind == "done":
                    meta = dict(ev)
                    meta["conversation_id"] = cid
                    meta["turn_id"] = turn_id
                    ev = {**meta, "event": "done"}
                elif kind == "error":
                    meta = dict(ev)
                payload = {k: v for k, v in ev.items() if k != "event"}
                yield {"event": kind, "data": json.dumps(payload, ensure_ascii=False)}
                if kind in ("done", "error"):
                    break
        except asyncio.CancelledError:
            # 前端点“停止”/断网：落 cancelled，并让上层生成器关闭（真正中止 decode）
            _persist(turn_id, cid, "".join(text_parts), sources, meta, cancelled=True)
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("SSE 生成异常")
            meta = {"event": "error", "code": "INTERNAL", "message": str(exc)[:200]}
            yield {"event": "error",
                   "data": json.dumps({"code": "INTERNAL", "message": str(exc)[:200]},
                                      ensure_ascii=False)}
        _persist(turn_id, cid, "".join(text_parts), sources, meta)

    return EventSourceResponse(event_gen(), ping=15)


@router.post("", response_model=ChatResponse)
async def chat(req: ChatRequest) -> ChatResponse:
    cid, turn_id, _ = _resolve_conversation(req)
    history = conv_store.get_history(cid) or None
    rag = get_rag_service()
    turn_id_var.set(turn_id)

    try:
        result = await rag.answer(req.question, history=history, top_k=req.top_k)
    except asyncio.CancelledError:
        _persist(turn_id, cid, "", [], {}, cancelled=True)
        raise
    except Exception as exc:  # noqa: BLE001
        conv_store.fail_turn(turn_id, exc)
        raise HTTPException(status_code=500, detail="生成失败") from exc

    lat = LatencyOut(**(result.get("latency") or {}))
    sources = [SourceOut(**{k: s.get(k) for k in SourceOut.model_fields if k in s})
               for s in (result.get("sources") or [])]
    meta = {**result, "event": "done" if not result.get("error") else "error"}
    _persist(turn_id, cid, result.get("answer", ""), result.get("sources") or [], meta)
    return ChatResponse(
        turn_id=turn_id, conversation_id=cid, answer=result.get("answer", ""),
        sources=sources, insufficient=result.get("insufficient", False),
        faithful=result.get("faithful", True), extractive=result.get("extractive", False),
        cached=result.get("cached", False), intent=result.get("intent", "unknown"),
        backend=result.get("backend", ""), latency=lat,
    )
