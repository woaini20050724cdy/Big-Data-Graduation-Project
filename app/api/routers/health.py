# -*- coding: utf-8 -*-
"""健康检查：索引状态 + 生成后端链路 + 语料覆盖（前端状态栏与部署验收都读它）。"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from collections import Counter
from urllib.parse import urlparse

from fastapi import APIRouter

import config
from app.api.deps import get_answer_cache, get_llm_service, get_retrieval_service
from app.core.logging import get_logger
from app.core.settings import get_settings
from app.services.structured_service import structured_status

router = APIRouter(prefix="/api", tags=["health"])
log = get_logger(__name__)

_pending_load = False
_CORPUS_CACHE: dict = {"key": None, "data": None}
_LAST_STRUCTURED_VER: dict = {"v": None}


def _docs_version(path: str) -> str:
    """与 RetrievalService._compute_version 保持一致的索引版本指纹。"""
    try:
        st = os.stat(path)
        return hashlib.sha1(f"{st.st_mtime_ns}:{st.st_size}".encode()).hexdigest()[:12]
    except OSError:
        return ""


def _index_building() -> dict | None:
    """索引构建中判定：后台 index 任务在跑，或构建脚本持有锁文件。"""
    try:
        from app.repositories import ops
        job = ops.running_job("index")
        if job:
            return {"source": "job", "job_id": job.get("id"),
                    "started_at": job.get("started_at"), "progress": job.get("progress")}
    except Exception:  # noqa: BLE001
        pass
    try:
        from src import build_lock
        lock = build_lock.read()
        if lock:
            return {"source": "script", "script": lock.get("script") or "",
                    "started_at": lock.get("started_at") or "", "pid": lock.get("pid")}
    except Exception:  # noqa: BLE001
        pass
    return None


def _corpus_coverage() -> dict:
    """语料覆盖快照：来源数/域名/层级分布（按 manifest mtime 缓存，避免每次全量读）。"""
    path = os.path.join(config.RAW_DIR, "manifest.jsonl")
    try:
        key = (os.path.getmtime(path), os.path.getsize(path))
    except OSError:
        return {"sources": 0, "domains": [], "by_level": {}}
    if _CORPUS_CACHE["key"] == key and _CORPUS_CACHE["data"]:
        return _CORPUS_CACHE["data"]
    domains, levels, types = Counter(), Counter(), Counter()
    n = 0
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except Exception:
                    continue
                n += 1
                host = (urlparse(e.get("url") or "").hostname or "").lower()
                if host:
                    domains[host] += 1
                levels[e.get("source_level") or config.source_level_of(e.get("url") or "")] += 1
                types["file" if str(e.get("type", "html")) != "html" else "page"] += 1
    except OSError:
        pass
    data = {"sources": n, "domains": sorted(domains),
            "top_domains": domains.most_common(8),
            "by_level": dict(sorted(levels.items())),
            "pages": types.get("page", 0), "files": types.get("file", 0)}
    _CORPUS_CACHE.update(key=key, data=data)
    return data


_QUALITY_CACHE: dict = {"key": None, "data": None}


def _corpus_quality() -> dict:
    """语料质量快照（D5）：政策正文 chunk 数 / 制度份数 / 公示名单噪声占比（按 docs mtime 缓存）。"""
    path = os.path.join(config.PROCESSED_DIR, "docs.jsonl")
    try:
        key = (os.path.getmtime(path), os.path.getsize(path))
    except OSError:
        return {}
    if _QUALITY_CACHE["key"] == key and _QUALITY_CACHE["data"]:
        return _QUALITY_CACHE["data"]
    chunks, policy, notice, policy_titles = 0, 0, 0, set()
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                chunks += 1
                dt = d.get("doc_type") or ""
                if dt == "policy":
                    policy += 1
                    policy_titles.add(d.get("title") or d.get("url") or "")
                elif dt == "notice_list":
                    notice += 1
    except OSError:
        return {}
    data = {"chunks": chunks, "policies": len(policy_titles), "policy_chunks": policy,
            "notice_chunks": notice,
            "notice_ratio": round(notice / max(1, chunks), 3)}
    _QUALITY_CACHE.update(key=key, data=data)
    return data


@router.get("/health")
async def health() -> dict:
    global _pending_load
    retrieval = get_retrieval_service()
    backend = get_llm_service().health()
    # 索引是后建的（如刚跑完重建任务）：后台补载一次，下一次轮询即恢复 ok，无需重启服务
    docs = os.path.join(str(get_settings().index_dir), "docs.jsonl")
    if not retrieval.ready and not _pending_load and os.path.exists(docs):
        _pending_load = True

        async def _load():
            global _pending_load
            try:
                await retrieval.ensure_loaded()
            finally:
                _pending_load = False

        asyncio.create_task(_load())
    status = retrieval.status()

    # 索引状态：构建中（脚本锁或后台任务）→ 前端展示提示；重建完成但服务仍持旧索引 → 后台热替换
    building = _index_building()
    index_dir = str(get_settings().index_dir)
    docs_new = os.path.join(index_dir, "docs.jsonl")
    if retrieval.ready and not building and not _pending_load:
        new_ver = _docs_version(docs_new)
        if new_ver and new_ver != retrieval.index_version:
            _pending_load = True

            async def _hot_reload():
                global _pending_load
                try:
                    await retrieval.reload()
                    get_answer_cache().clear()
                    log.info("索引已更新，自动热替换完成：%s", retrieval.status())
                except Exception as exc:  # noqa: BLE001
                    log.warning("索引热替换失败：%s", exc)
                finally:
                    _pending_load = False

            asyncio.create_task(_hot_reload())

    structured = structured_status()
    # 结构化数据重建后：进程内缓存已由 structured_status→ensure_fresh 刷新，
    # 这里再清一次答案缓存（key 已含 data_version，双保险）
    try:
        from src.structured import data_version as _sver
        sver = _sver()
        if _LAST_STRUCTURED_VER["v"] is not None and sver != _LAST_STRUCTURED_VER["v"]:
            get_answer_cache().clear()
            log.info("结构化数据已更新（%s → %s），答案缓存已清空", _LAST_STRUCTURED_VER["v"], sver)
        _LAST_STRUCTURED_VER["v"] = sver
    except Exception:  # noqa: BLE001
        sver = ""
    warnings = []
    if not status["ready"]:
        warnings.append("index_missing: 索引未构建，问答返回引导提示")
    if not backend["backend"]:
        warnings.append("no_backend: 所有生成后端不可用")
    if status["ready"] and not status["dense_ok"]:
        warnings.append("dense_unavailable: 已降级为 BM25 检索")
    missing = [k for k in ("fees", "plan_2026", "lab_centers", "teacher_ratio")
               if not structured.get(k)]
    if missing:
        warnings.append("structured_missing: %s 缺失，相关计算题将退化为通用检索"
                        % ",".join(missing))
    if structured.get("last_error"):
        warnings.append("structured_error: %s" % str(structured["last_error"])[:120])
    corpus = _corpus_coverage()
    adm = structured.get("admission_scores") or {}
    corpus["admission_provinces"] = adm.get("provinces", 0)
    corpus["admission_years"] = adm.get("years", [])
    corpus.update(_corpus_quality())
    return {
        "status": "ok" if status["ready"] else "degraded",
        "index_size": status["index_size"],
        "index_version": status["index_version"],
        "structured_version": sver,
        "dense_ok": status["dense_ok"],
        "intent_mode": get_settings().intent_mode,
        "index_error": status["error"],
        "index_building": bool(building),
        "index_building_info": building or {},
        "backend": backend,
        "structured": structured,
        "corpus": corpus,
        "cache": get_answer_cache().stats(),
        "warnings": warnings,
    }
