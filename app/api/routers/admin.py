# -*- coding: utf-8 -*-
"""运维路由：长任务（采集 / 建索引 / 审计）与用量账本。

长任务统一走 ``app.tasks.runner``：子进程 + 行日志 → 事件总线 → SSE；
同一时刻只允许一个长任务，避免采集/建索引与问答抢 CPU。
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time

from fastapi import APIRouter, Body, Depends, HTTPException
from sse_starlette.sse import EventSourceResponse

from app.api.deps import (get_answer_cache, get_llm_service, get_retrieval_service,
                          reload_llm_service)
from app.core.logging import get_logger
from app.core.security import verify_token
from app.core.settings import get_settings
from app.repositories import ops
from app.schemas.ops import CrawlDiscoverIn, JobStartIn, KeywordCrawlParams
from app.tasks import runner

router = APIRouter(prefix="/api/admin", tags=["admin"], dependencies=[Depends(verify_token)])
log = get_logger(__name__)

# kind -> scripts 相对路径（cwd = 项目根，由 runner 负责）
_SCRIPTS = {
    "crawl": "scripts/crawl_njupt_full.py",
    "keyword_crawl": "scripts/crawl_keywords.py",   # 界面称“定向补采”
    "index": "scripts/run_data_pipeline.py",
}


def _build_cmd(body: JobStartIn) -> list[str]:
    kind = body.kind
    max_pages = body.max_pages
    if kind == "keyword_crawl":
        p = body.params or KeywordCrawlParams()
        kws = [str(k).strip() for k in p.keywords if str(k).strip()]
        pids = [str(x).strip() for x in p.profile_ids if str(x).strip()]
        if not kws and not pids:
            raise HTTPException(status_code=400, detail="请选择主题包或输入至少一个关键词")
        cmd = [sys.executable, "-X", "utf8", _SCRIPTS[kind]]
        if pids:
            cmd += ["--profiles", ",".join(pids[:20])]
        if kws:
            cmd += ["--keywords", ",".join(kws[:20])]
        hosts = [str(h).strip() for h in p.hosts if str(h).strip()]
        if hosts:
            cmd += ["--hosts", ",".join(hosts[:20])]
        mp = p.max_pages or max_pages
        if mp:
            cmd += ["--max-pages", str(int(mp))]
        if p.max_depth is not None:
            cmd += ["--max-depth", str(int(p.max_depth))]
        cmd += ["--download-files" if p.download_files else "--no-download-files"]
        if p.discover_only:
            cmd += ["--discover-only"]
        else:
            if p.auto_index:
                cmd += ["--auto-index"]
            if p.audit:
                cmd += ["--audit"]
        run_id = p.run_id or ("kw_" + time.strftime("%Y%m%d_%H%M%S"))
        cmd += ["--run-id", run_id]
        return cmd
    cmd = [sys.executable, _SCRIPTS[kind]]
    if kind == "index":
        cmd.append(kind)
    if max_pages and kind == "crawl":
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
    cmd = _build_cmd(body)
    params: dict = {"max_pages": body.max_pages}
    reload_after = body.kind == "index"
    run_id = None
    if body.kind == "keyword_crawl":
        p = body.params or KeywordCrawlParams()
        run_id = p.run_id or ("kw_" + time.strftime("%Y%m%d_%H%M%S"))
        params = {"max_pages": p.max_pages or body.max_pages, "run_id": run_id,
                  "keywords": p.keywords, "profile_ids": p.profile_ids, "hosts": p.hosts,
                  "discover_only": p.discover_only, "auto_index": p.auto_index,
                  "audit": p.audit}
        reload_after = bool(p.auto_index and not p.discover_only)
    job_id = runner.start_process(
        body.kind, cmd, params,
        on_success=_reload_after_index if reload_after else None)
    return {"job_id": job_id, "kind": body.kind, "cmd": cmd, "run_id": run_id}


@router.get("/crawl/profiles")
async def crawl_profiles() -> dict:
    """主题包列表 + 缺口推荐词（供管理页定向补采选择）。"""
    from src.discover import load_profiles, recommended_keywords

    rec = await asyncio.to_thread(recommended_keywords)
    return {"profiles": load_profiles(), **rec}


@router.post("/crawl/discover")
async def crawl_discover(body: CrawlDiscoverIn) -> dict:
    """候选预览（只读本地链接图，不联网、不写盘）。"""
    from src.discover import build_plan

    p = await asyncio.to_thread(
        build_plan, body.profile_ids, body.keywords, body.hosts or None,
        None, None, None, False, body.limit)
    if p.get("error"):
        raise HTTPException(status_code=400, detail=p["error"])
    return {"stats": p["stats"], "keywords": p["keywords"], "hosts": p["hosts"],
            "preview": p.get("preview", {"pages": [], "files": []})}


_RUN_ID_RE = re.compile(r"^[A-Za-z0-9_\-]+$")


def _runs_dir() -> str:
    import config
    return os.path.join(str(config.DATA_DIR), "crawl", "runs")


@router.get("/crawl/runs")
async def crawl_runs(limit: int = 10) -> list[dict]:
    d = _runs_dir()
    if not os.path.isdir(d):
        return []
    files = sorted((os.path.join(d, n) for n in os.listdir(d) if n.endswith(".json")),
                   key=lambda p: os.path.getmtime(p), reverse=True)[:max(1, min(limit, 50))]
    out = []
    for p in files:
        try:
            with open(p, "r", encoding="utf-8") as f:
                r = json.load(f)
        except Exception:
            continue
        pl = r.get("plan") or {}
        fe = r.get("fetch") or {}
        ix = r.get("index") or {}
        out.append({
            "run_id": r.get("run_id") or os.path.basename(p)[:-5],
            "started_at": r.get("started_at"), "finished_at": r.get("finished_at"),
            "elapsed_s": r.get("elapsed_s"),
            "profiles": pl.get("profiles") or [],
            "keywords": [k.get("keyword") for k in (pl.get("keywords") or [])],
            "discover_only": bool(r.get("discover_only")),
            "pages_ok": fe.get("pages_ok", 0), "files_ok": fe.get("files_ok", 0),
            "pages_rejected": fe.get("pages_rejected", 0),
            "files_rejected": fe.get("files_rejected", 0),
            "failures": len(fe.get("failures") or []),
            "chunks_before": ix.get("chunks_before"), "chunks_after": ix.get("chunks_after"),
            "report_md": r.get("report_md"), "error": r.get("error"),
        })
    return out


@router.get("/crawl/runs/{run_id}")
async def crawl_run_detail(run_id: str) -> dict:
    if not _RUN_ID_RE.match(run_id):
        raise HTTPException(status_code=400, detail="非法 run_id")
    p = os.path.join(_runs_dir(), f"{run_id}.json")
    if not os.path.exists(p):
        raise HTTPException(status_code=404, detail="采集记录不存在")
    try:
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"读取失败：{exc}") from exc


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


# ---------------------------------------------------------------- 模型 / API Key 配置（免改 .env）
@router.get("/llm/config")
async def llm_config_get() -> dict:
    """当前生效的模型/API 配置（API Key 仅掩码）+ 各后端健康状态。"""
    from app.core.llm_config import public_config

    return public_config(get_settings(), get_llm_service().health())


@router.put("/llm/config")
async def llm_config_put(payload: dict = Body(...)) -> dict:
    """保存模型/API 配置（API Key 加密落盘）并热切换生成后端，无需重启服务。"""
    from app.core.llm_config import public_config, save_config

    try:
        save_config(payload, get_settings())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    svc = reload_llm_service()
    log.info("模型/API 配置已更新：backend=%s active=%s",
             get_settings().llm_backend, svc.primary_name)
    return public_config(get_settings(), svc.health())


@router.post("/llm/test")
async def llm_config_test(payload: dict = Body(default={})) -> dict:
    """连通性测试：用当前（或请求中临时给出的）base_url/model/key 发一次最小请求。"""
    from app.core.llm_config import test_provider

    try:
        return await test_provider(payload, get_settings())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.delete("/llm/config")
async def llm_config_reset() -> dict:
    """清除运行时覆盖，回退 .env 配置并热重载后端。"""
    from app.core.llm_config import reset_config

    reset_config(get_settings())
    svc = reload_llm_service()
    return {"ok": True, "backend": svc.health()}


@router.get("/index")
async def index_status() -> dict:
    status = get_retrieval_service().status()
    status["cache"] = get_answer_cache().stats()
    return status
