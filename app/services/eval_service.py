# -*- coding: utf-8 -*-
"""评估服务：在 Web 端复跑 ``tests/testset.json``，逐题落库并推送进度。

指标口径与 ``src/evaluate.py`` 完全一致（复用其函数），因此与
``scripts/run_eval.py`` 的数字可比：分词 F1 / 关键词覆盖 / 数字匹配 /
来源命中 / 信息不足（负样本）。

约束（方案 §16.1）：并发固定为 1、逐题落库支持断点续跑、命中答案缓存
时不重复消耗 API 额度。
"""
from __future__ import annotations

import time

from app.core.logging import get_logger
from app.repositories import ops
from src.evaluate import (exact_match, is_refusal, keyword_coverage, load_testset,
                          number_match, token_f1)
from src.rag import SYSTEM_PROMPT

log = get_logger(__name__)


def _norm_url(u: str) -> str:
    return (u or "").replace("https://", "http://")


def _source_hit(sources: list[dict], expected: list[str], k: int):
    got = {_norm_url(s.get("url", "")) for s in sources[:k]}
    exp = {_norm_url(u) for u in expected}
    if not exp:
        return None
    return any(u in got for u in exp)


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
        max_tokens = cfg.get("max_tokens")
        resume = bool(cfg.get("resume", True))
        comparison = bool(cfg.get("comparison", False))

        testset = load_testset(testset_path)
        if limit and limit > 0:
            testset = testset[:limit]
        total = len(testset)
        top_k = self.settings.retrieve_top_k

        done_seqs = ops.eval_case_seqs(run_id) if resume else set()
        agg: dict[str, list[float]] = {}
        norag_f1: list[float] = []
        started = time.perf_counter()

        for i, item in enumerate(testset):
            question = item.get("question", "")
            if i in done_seqs:
                emit({"type": "progress", "progress": round((i + 1) * 100 / total, 1),
                      "note": f"跳过已完成第 {i + 1} 题"})
                continue

            gold = item.get("gold", "")
            src_urls = item.get("source_urls", []) or []
            keywords = item.get("keywords", []) or []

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

            metrics = {
                "exact": exact_match(gold, pred),
                "f1": round(token_f1(gold, pred), 4),
                "kw_cov": round(keyword_coverage(keywords, pred), 4),
                "num_match": number_match(gold, pred),
                "source_hit": _source_hit(sources, src_urls, top_k),
                "insufficient": bool(res.get("insufficient", False)),
                "refused": is_refusal(pred),
                "cached": bool(res.get("cached", False)),
                "top_score": round(float(res.get("sources")[0].get("score", 0.0)), 4)
                if sources else 0.0,
            }

            if comparison:
                metrics["norag_f1"] = await self._norag_f1(question, gold, max_tokens)

            ops.add_eval_case(run_id, i, question, gold, pred, metrics,
                              int(elapsed * 1000), sources)
            self._accumulate(agg, metrics, src_urls)
            if metrics.get("norag_f1") is not None:
                norag_f1.append(float(metrics["norag_f1"]))

            summary = self._summary(agg, len(agg.get("_neg", [])), norag_f1, total)
            ops.update_eval_run(run_id, summary=summary)
            emit({
                "type": "case",
                "progress": round((i + 1) * 100 / total, 1),
                "case": {
                    "seq": i, "question": question, "gold": gold, "answer": pred,
                    "metrics": metrics, "elapsed_ms": int(elapsed * 1000),
                },
                "summary": summary,
            })

        summary = self._summary(agg, len(agg.get("_neg", [])), norag_f1, total)
        summary["count"] = total
        summary["elapsed_s"] = round(time.perf_counter() - started, 1)
        return {"run_id": run_id, "summary": summary, "count": total}

    # ------------------------------------------------------------ 内部
    @staticmethod
    def _accumulate(agg: dict, metrics: dict, src_urls: list) -> None:
        if not src_urls:
            agg.setdefault("_neg", []).append(1.0 if (metrics["insufficient"] or metrics["refused"]) else 0.0)
            return
        for key in ("exact", "f1", "kw_cov"):
            agg.setdefault(key, []).append(float(metrics[key] or 0.0))
        if metrics.get("source_hit") is not None:
            agg.setdefault("source_hit", []).append(1.0 if metrics["source_hit"] else 0.0)
        if metrics.get("num_match") is not None:
            agg.setdefault("num_match", []).append(float(metrics["num_match"]))

    @staticmethod
    def _summary(agg: dict, neg_count: int, norag_f1: list[float], total: int) -> dict:
        summary = {k: round(sum(v) / len(v), 4) for k, v in agg.items() if v and not k.startswith("_")}
        if agg.get("_neg"):
            summary["insufficient"] = round(sum(agg["_neg"]) / len(agg["_neg"]), 4)
        summary["negative"] = neg_count
        summary["count"] = total
        if norag_f1:
            summary["norag_f1"] = round(sum(norag_f1) / len(norag_f1), 4)
        return summary

    async def _norag_f1(self, question: str, gold: str, max_tokens) -> float | None:
        """无检索对照：只给问题，不用资料。"""
        try:
            text = await self.backend.complete(
                [{"role": "system", "content": SYSTEM_PROMPT},
                 {"role": "user", "content": f"【问题】\n{question}"}],
                max_tokens=int(max_tokens or 96))
            return round(token_f1(gold, text), 4)
        except Exception as exc:  # noqa: BLE001
            log.warning("无检索对照生成失败：%s", exc)
            return None
