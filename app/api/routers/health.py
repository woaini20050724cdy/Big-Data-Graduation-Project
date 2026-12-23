# -*- coding: utf-8 -*-
"""健康检查：索引状态 + 生成后端链路（前端状态栏与部署验收都读它）。"""
from __future__ import annotations

import asyncio
import os

from fastapi import APIRouter

from app.api.deps import get_answer_cache, get_llm_service, get_retrieval_service
from app.core.settings import get_settings
from app.services.structured_service import structured_status

router = APIRouter(prefix="/api", tags=["health"])

_pending_load = False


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
    structured = structured_status()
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
    return {
        "status": "ok" if status["ready"] else "degraded",
        "index_size": status["index_size"],
        "index_version": status["index_version"],
        "dense_ok": status["dense_ok"],
        "index_error": status["error"],
        "backend": backend,
        "structured": structured,
        "cache": get_answer_cache().stats(),
        "warnings": warnings,
    }
