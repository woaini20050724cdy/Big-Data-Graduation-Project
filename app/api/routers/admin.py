# -*- coding: utf-8 -*-
"""运维路由：长任务（采集 / 建索引 / 审计）与用量账本。

长任务统一走 ``app.tasks.runner``：子进程 + 行日志 → 事件总线 → SSE；
同一时刻只允许一个长任务，避免采集/建索引与问答抢 CPU。
"""
from __future__ import annotations

import asyncio
import json
import sys

from fastapi import APIRouter, Depends, HTTPException
from sse_starlette.sse import EventSourceResponse

from app.api.deps import get_answer_cache, get_llm_service, get_retrieval_service
from app.core.logging import get_logger
from app.core.security import verify_token
from app.repositories import ops
from app.schemas.ops import JobStartIn
from app.tasks import runner

router = APIRouter(prefix="/api/admin", tags=["admin"], dependencies=[Depends(verify_token)])
log = get_logger(__name__)

# kind -> scripts 相对路径（cwd = 项目根，由 runner 负责）
_SCRIPTS = {
    "crawl": "scripts/crawl_njupt_full.py",
    "targeted": "scripts/crawl_targeted.py",
    "admission": "scripts/crawl_admission.py",
    "index": "scripts/run_data_pipeline.py",
    "audit": "scripts/run_data_pipeline.py",
}


def _build_cmd(kind: str, max_pages: int | None) -> list[str]:
    cmd = [sys.executable, _SCRIPTS[kind]]
    if kind in ("index", "audit"):
        cmd.append(kind)
    if max_pages and kind in ("crawl", "targeted"):
        cmd += ["--max-pages", str(int(max_pages))]
    return cmd


async def _reload_after_index() -> None:
    """建索引成功后热替换检索实例，并清空答案缓存（旧答案对应旧语料）。"""
    await get_retrieval_service().reload()
    get_answer_cache().clear()
    log.info("索引热替换完成：%s", get_retrieval_service().status())


@router.get("/jobs")
async def list_jobs(limit: int = 20) -> list[dict]:
    return ops.list_jobs(limit)


@router.post("/jobs")
async def start_job(body: JobStartIn) -> dict:
    if ops.running_job() is not None:
        raise HTTPException(status_code=409, detail="已有长任务在运行，请先停止或等待完成")
    cmd = _build_cmd(body.kind, body.max_pages)
    job_id = runner.start_process(
        body.kind, cmd, {"max_pages": body.max_pages},
        on_success=_reload_after_index if body.kind == "index" else None)
    return {"job_id": job_id, "kind": body.kind, "cmd": cmd}


@router.get("/jobs/{job_id}")
async def get_job(job_id: str) -> dict:
    job = ops.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return job


@router.post("/jobs/{job_id}/stop")
async def stop_job(job_id: str) -> dict:
    if ops.get_job(job_id) is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    stopped = await runner.stop(job_id)
    return {"ok": stopped}


@router.get("/jobs/{job_id}/stream")
async def stream_job(job_id: str):
    job = ops.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    queue = runner.subscribe(job_id)

    async def gen():
        try:
            yield {"event": "snapshot",
                   "data": json.dumps({"type": "snapshot", "job": job}, ensure_ascii=False)}
            if job["status"] in ("succeeded", "failed", "cancelled"):
                return
            while True:
                try:
                    ev = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    continue
                yield {"event": ev.get("type", "message"),
                       "data": json.dumps(ev, ensure_ascii=False)}
                if ev.get("type") == "done":
                    return
        finally:
            runner.unsubscribe(job_id, queue)

    return EventSourceResponse(gen(), ping=15)


@router.get("/usage")
async def usage() -> dict:
    ledger = get_llm_service().ledger
    return {"snapshot": ledger.snapshot(), "backend": get_llm_service().health()}


@router.get("/index")
async def index_status() -> dict:
    status = get_retrieval_service().status()
    status["cache"] = get_answer_cache().stats()
    return status
