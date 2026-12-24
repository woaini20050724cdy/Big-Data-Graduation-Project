# -*- coding: utf-8 -*-
"""已知缺口登记（data/structured/coverage_known_gaps.json）匹配与固定短答。

资料确无的主题（各学院人数、实验楼栋数、食堂数量、分学院获奖人数、桃苑位置…）
命中后直接返回四段式短答（结论/已查/可查/建议），不调 LLM、不检索瞎猜，
避免模型用相近数据冒充（如用全校 33432 充当学院人数）。
"""
from __future__ import annotations

import json
import os
import re

import config

_CACHE = None


def _load():
    global _CACHE
    if _CACHE is None:
        path = os.path.join(config.STRUCTURED_DIR, "coverage_known_gaps.json")
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            for g in data.get("gaps", []):
                g["_re"] = [re.compile(p) for p in g.get("patterns", [])]
                g["_ex"] = [re.compile(p) for p in g.get("exclude", [])]
            _CACHE = data.get("gaps", [])
        except Exception:  # noqa: BLE001
            _CACHE = []
    return _CACHE


def match_known_gap(query: str):
    """返回命中的缺口条目（dict）或 None。按登记顺序匹配（更具体的在前）。"""
    q = (query or "").strip()
    if not q:
        return None
    for g in _load():
        if any(rx.search(q) for rx in g.get("_ex", [])):
            continue
        for rx in g.get("_re", []):
            if rx.search(q):
                return g
    return None


def known_gap_answer(gap: dict, checked: list[str] | None = None) -> dict:
    """把缺口条目渲染成四段式短答 + 来源（官方入口）。"""
    from src.rag import build_refusal
    text = build_refusal(missing=gap.get("missing") or gap.get("name") or "该问题的相关信息",
                         titles=checked, hint=gap.get("hint", ""),
                         suggestions=gap.get("suggestions"))
    sources = []
    hint = gap.get("hint") or ""
    m = re.search(r"([a-z0-9.-]+\.njupt\.edu\.cn)", hint)
    if m:
        domain = m.group(1)
        sources.append({"id": 1, "title": "南京邮电大学官方站点", "url": f"https://{domain}/",
                        "score": 1.0, "category": "官方入口", "domain": domain, "level": "L1"})
    return {"answer": text, "sources": sources, "insufficient": True,
            "structured": True, "gap": gap.get("id", "")}
