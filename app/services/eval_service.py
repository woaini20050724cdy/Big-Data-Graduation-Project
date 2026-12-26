# -*- coding: utf-8 -*-
"""评估服务：在 Web 端复跑 ``tests/testset.json``，逐题落库并推送进度。

指标口径与 ``src/evaluate.py`` 完全一致（共用 ``score_case`` / ``summarize``）：
- 判定 verdict：OK / GAP / WRONG 三分判定（主指标 OK 率），与 ``scripts/eval_suite.py`` 对齐；
- 回答层辅助指标：数字匹配 num_match / 来源命中 source_hit
  （来源命中优先按答案 ``[n]`` 引用判定）；
- 护栏指标：Context Recall / Context Precision（最终上下文）、引用编号一致性
  cite_ok（与 build_context 编号体系配套）、TTFT P50/P95（首 token 时延，验证速度/成本改善）；
- 已删除：分词 F1、无检索对照 F1、信息不足识别率。

约束（方案 §16.1）：并发固定为 1、逐题落库支持断点续跑、命中答案缓存
时不重复消耗 API 额度。
"""
from __future__ import annotations

import time

from app.core.logging import get_logger
from app.repositories import ops
from src.evaluate import load_testset, score_case, summarize

log = get_logger(__name__)


class EvalService:
    def __init__(self, rag, backend, retrieval, settings):
        self.rag = rag
        self.backend = backend
        self.retrieval = retrieval
        self.settings = settings

    async def run(self, job_id: str, run_id: str, cfg: dict,
                  emit) -> dict:
        """执行一次评估；``emit(event)`` 由任务执行器注入。"""
        testset_path = cfg.get("testset") or ""
        limit = int(cfg.get("limit") or 0)
        resume = bool(cfg.get("resume", True))

        testset = load_testset(testset_path)
        if limit and limit > 0:
            testset = testset[:limit]
        total = len(testset)
        top_k = self.settings.retrieve_top_k

        done_seqs = ops.eval_case_seqs(run_id) if resume else set()
        prev_metrics: dict[int, dict] = {}
        if done_seqs:
            for c in ops.list_eval_cases(run_id):
                if c.get("seq") in done_seqs:
                    prev_metrics[c["seq"]] = c.get("metrics") or {}
        computed: dict[int, dict] = {}
        started = time.perf_counter()

        for i, item in enumerate(testset):
            question = item.get("question", "")
            if i in done_seqs:
                computed[i] = prev_metrics.get(i) or {"verdict": "WRONG"}
                emit({"type": "progress", "progress": round((i + 1) * 100 / total, 1),
                      "note": f"跳过已完成第 {i + 1} 题"})
                continue

            gold = item.get("gold", "")
            t0 = time.perf_counter()
            try:
                res = await self.rag.answer(question, history=None, top_k=top_k)
            except Exception as exc:  # noqa: BLE001
                log.warning("第 %s 题评估失败：%s", i + 1, exc)
                res = {"answer": f"（生成失败：{str(exc)[:120]}）", "sources": [],
                       "insufficient": True}
            elapsed = time.perf_counter() - t0
            pred = res.get("answer", "")
            sources = res.get("sources", []) or []

            ttft = (res.get("latency") or {}).get("first_token_ms")
            metrics = score_case(item, pred, sources, contexts=res.get("contexts"),
                                 ttft_ms=ttft, answer_path=res.get("answer_path"))
            metrics["insufficient"] = bool(res.get("insufficient", False))
            metrics["cached"] = bool(res.get("cached", False))
            metrics["answer_path"] = res.get("answer_path", "")

            ops.add_eval_case(run_id, i, question, gold, pred, metrics,
                              int(elapsed * 1000), sources)
            computed[i] = metrics

            summary = summarize([computed[k] for k in sorted(computed)], total=total)
            ops.update_eval_run(run_id, summary=summary)
            emit({
                "type": "case",
                "progress": round((i + 1) * 100 / total, 1),
                "case": {
                    "seq": i, "question": question, "gold": gold, "answer": pred,
                    "metrics": metrics, "elapsed_ms": int(elapsed * 1000),
                    "sources": sources,
                },
                "summary": summary,
            })

        summary = summarize([computed[k] for k in sorted(computed)], total=total)
        summary["count"] = total
        summary["elapsed_s"] = round(time.perf_counter() - started, 1)
        return {"run_id": run_id, "summary": summary, "count": total}
