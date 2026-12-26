# -*- coding: utf-8 -*-
"""评估路由：启动评估（长任务）、进度 SSE 复用 ``/api/admin/jobs`` 的通道。

- ``POST /api/eval/runs`` 启动一次评估，返回 ``run_id`` + ``job_id``；
- 进度通过 ``GET /api/admin/jobs/{job_id}/stream`` 订阅（日志/逐题/汇总同一事件模型）；
- ``GET /api/eval/runs/{run_id}/export`` 导出 xlsx（复用 ``src.evaluate.export_excel``）。
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse

from app.api.deps import get_llm_service, get_rag_service, get_retrieval_service
from app.core.security import verify_token
from app.core.settings import BASE_DIR, get_settings
from app.repositories import ops
from app.schemas.ops import EvalStartIn, EvalStartOut
from app.services.eval_service import EvalService
from app.tasks import runner

router = APIRouter(prefix="/api/eval", tags=["eval"], dependencies=[Depends(verify_token)])

_REPORT_DIR = BASE_DIR / "dev" / "reports"


def _resolve_testset(raw: str | None) -> Path:
    path = Path(raw) if raw else (BASE_DIR / "tests" / "testset.json")
    if not path.is_absolute():
        path = (BASE_DIR / path).resolve()
    try:
        path.relative_to(BASE_DIR)
    except ValueError:
        raise HTTPException(status_code=403, detail="测试集路径必须在项目目录内") from None
    if not path.is_file():
        raise HTTPException(status_code=404, detail=f"测试集不存在：{path.name}")
    return path


@router.post("/runs", response_model=EvalStartOut)
async def start_run(body: EvalStartIn) -> EvalStartOut:
    if ops.running_job("eval") is not None:
        raise HTTPException(status_code=409, detail="已有评估任务在运行，请先停止或等待完成")
    testset = _resolve_testset(body.testset)
    retrieval = get_retrieval_service()
    backend = get_llm_service()
    rag = get_rag_service()
    settings = get_settings()

    params = body.model_dump()
    params["testset"] = str(testset)
    run_id = ops.create_eval_run(str(testset), params, backend.primary_name,
                                 retrieval.index_version)
    svc = EvalService(rag, backend, retrieval, settings)

    async def factory(job_id: str) -> dict:
        def emit(ev: dict) -> None:
            if "progress" in ev:
                ops.update_job(job_id, progress=ev["progress"])
            runner.publish(job_id, ev)

        try:
            result = await svc.run(job_id, run_id, params, emit)
        except asyncio.CancelledError:
            ops.update_eval_run(run_id, status="cancelled", finished=True)
            raise
        except Exception:
            ops.update_eval_run(run_id, status="failed", finished=True)
            raise
        ops.update_eval_run(run_id, status="succeeded", summary=result.get("summary"),
                            finished=True)
        return {"run_id": run_id, "summary": result.get("summary")}

    job_id = runner.start_task("eval", factory,
                               {"run_id": run_id, "limit": body.limit})
    return EvalStartOut(run_id=run_id, job_id=job_id)


@router.get("/runs")
async def list_runs(limit: int = 30) -> list[dict]:
    return ops.list_eval_runs(limit)


@router.get("/runs/{run_id}")
async def get_run(run_id: str) -> dict:
    run = ops.get_eval_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="评估批次不存在")
    return {"run": run, "cases": ops.list_eval_cases(run_id)}


@router.post("/runs/{run_id}/stop")
async def stop_run(run_id: str) -> dict:
    job = ops.running_job("eval")
    if job is None:
        raise HTTPException(status_code=409, detail="当前没有运行中的评估任务")
    await runner.stop(job["id"])
    ops.update_eval_run(run_id, status="cancelled", finished=True)
    return {"ok": True, "job_id": job["id"]}


@router.get("/runs/{run_id}/export")
async def export_run(run_id: str) -> FileResponse:
    run = ops.get_eval_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="评估批次不存在")
    cases = ops.list_eval_cases(run_id)
    rows = []
    for c in cases:
        m = c.get("metrics") or {}
        rows.append({
            "id": c["seq"], "question": c["question"], "gold": c["gold"],
            "pred": c["answer"], "verdict": m.get("verdict"),
            "keypoint_cov": m.get("keypoint_cov"),
            "num_match": m.get("num_match"),
            "source_hit": m.get("source_hit"), "source_basis": m.get("source_basis"),
            "cited": m.get("cited"), "refused": m.get("refused"),
            "top_score": m.get("top_score"),
            "ctx_recall": m.get("ctx_recall"), "ctx_precision": m.get("ctx_precision"),
            "ctx_chunks": m.get("ctx_chunks"), "ctx_rel": m.get("ctx_rel"),
            "cite_ok": m.get("cite_ok"), "cite_total": m.get("cite_total"),
            "cite_invalid": m.get("cite_invalid"),
            "num_total": m.get("num_total"), "num_halluc": m.get("num_halluc"),
            "halluc_rate": m.get("halluc_rate"), "halluc_nums": m.get("halluc_nums"),
            "ttft_ms": m.get("ttft_ms"),
            "elapsed": round((c.get("elapsed_ms") or 0) / 1000, 2),
            "sources": c.get("sources") or [],
        })
    from src.evaluate import export_excel

    _REPORT_DIR.mkdir(parents=True, exist_ok=True)
    out = _REPORT_DIR / f"eval_{run_id}.xlsx"
    try:
        export_excel({"summary": run.get("summary") or {}, "rows": rows}, str(out), meta={
            "测试集": Path(run["testset"]).name,
            "样本数": len(rows),
            "索引": run.get("index_version") or "—",
            "模型": run.get("model") or "—",
        })
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return FileResponse(str(out), filename=out.name,
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
