# -*- coding: utf-8 -*-
"""确定性问答路径：查表 / 计算 / 学校级指标正则取数。

这些能力在 API 模型下依然更快、更可溯源，因此迁移时原样保留
（逻辑取自 ``src/rag.py::_answer_single`` 的结构化分支）。
"""
from __future__ import annotations

from app.core.logging import get_logger

log = get_logger(__name__)


def structured_status() -> dict:
    """结构化数据可用性快照（/health 展示，缺数据要能一眼看见）。"""
    from src.structured import structured_status as _status
    try:
        return _status()
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)[:120]}


def structured_answer(query: str) -> dict | None:
    """命中即返回 {answer, sources, ...}；未命中或数据缺失返回 None。"""
    try:
        from src.rag import _prov_tail, school_fact
        from src.structured import (area_share, fee_calc, format_area, format_fee,
                                    format_list, format_lookup, format_plan,
                                    format_sum, format_teacher, format_total,
                                    plan_sum, source_url, table_list, table_lookup,
                                    table_sum, table_total, teacher_ratio)

        sf = school_fact(query)
        if sf:
            if any(k in query for k in ("电话", "地址", "联系方式")):
                src_url, src_title = "https://zs.njupt.edu.cn/", "本科招生网"
            else:
                src_url, src_title = "http://www.njupt.edu.cn/17220/list.htm", "学校简介"
            return {"answer": sf + _prov_tail(src_title, "数据截至该页面发布时"),
                    "sources": [{"id": 1, "title": src_title, "url": src_url,
                                 "score": 1.0, "category": "学校概况"}],
                    "insufficient": False, "top_score": 1.0, "structured": True}

        hit = table_lookup(query)
        if hit:
            return {"answer": format_lookup(hit) + _prov_tail(
                        f"录取分数统计表（{hit['sheet']}）", "按省份/批次/专业统计"),
                    "sources": [{"id": 1, "title": f"录取分数统计（{hit['sheet']}）",
                                 "url": source_url(hit["source"]), "score": 1.0,
                                 "category": "招生数据"}],
                    "insufficient": False, "top_score": 1.0, "structured": True}

        hs = table_sum(query)
        if hs:
            return {"answer": format_sum(hs) + _prov_tail(
                        f"招生计划表（{hs['sheet']}）", "按专业统计"),
                    "sources": [{"id": 1, "title": f"招生计划（{hs['sheet']}）",
                                 "url": source_url(hs["source"]), "score": 1.0,
                                 "category": "招生数据"}],
                    "insufficient": False, "top_score": 1.0, "structured": True}

        ht2 = table_total(query)
        if ht2:
            return {"answer": format_total(ht2) + _prov_tail("各专业录取分数统计表", "按 30 个省份汇总"),
                    "sources": [{"id": 1, "title": "各专业录取分数统计",
                                 "url": source_url(ht2.get("source", "")),
                                 "score": 1.0, "category": "招生数据"}],
                    "insufficient": False, "top_score": 1.0, "structured": True}

        hl = table_list(query)
        if hl:
            if hl.get("missing"):
                title, scope = "各专业录取分数统计表", "覆盖范围见答案"
            else:
                title, scope = f"录取分数统计（{hl['sheet']}）", "按专业列出最低分/人数"
            return {"answer": format_list(hl) + _prov_tail(title, scope),
                    "sources": [{"id": 1, "title": title,
                                 "url": source_url(hl.get("source", "")),
                                 "score": 1.0, "category": "招生数据"}],
                    "insufficient": bool(hl.get("missing")), "top_score": 1.0,
                    "structured": True}

        hp = plan_sum(query)
        if hp:
            return {"answer": format_plan(hp) + _prov_tail("2026 年综合评价招生简章", "按首选/再选科目筛选"),
                    "sources": [{"id": 1, "title": "南京邮电大学2026年综合评价招生简章",
                                 "url": "https://zs.njupt.edu.cn/_t151/2026/0428/c2585a301108/page.htm",
                                 "score": 1.0, "category": "招生"}],
                    "insufficient": False, "top_score": 1.0, "structured": True}

        hf = fee_calc(query)
        if hf:
            return {"answer": format_fee(hf) + _prov_tail("2026 年普通本科招生章程", "按四年标准不变估算"),
                    "sources": [{"id": 1, "title": "南京邮电大学2026年普通本科招生章程",
                                 "url": "https://zs.njupt.edu.cn/2562/list.htm",
                                 "score": 1.0, "category": "招生"}],
                    "insufficient": False, "top_score": 1.0, "structured": True}

        ha = area_share(query)
        if ha:
            return {"answer": format_area(ha) + _prov_tail(
                        "2023-2024 学年本科教学质量报告 表3-2", "面积口径见原表"),
                    "sources": [{"id": 1, "title": "2023-2024学年本科教学质量报告 表3-2",
                                 "url": "https://jwc.njupt.edu.cn/", "score": 1.0,
                                 "category": "本科教学"}],
                    "insufficient": False, "top_score": 1.0, "structured": True}

        ht = teacher_ratio(query)
        if ht:
            return {"answer": format_teacher(ht) + _prov_tail(
                        "2023-2024 学年本科教学质量报告", "按专任/外聘/折合教师计算"),
                    "sources": [{"id": 1, "title": "2023-2024学年本科教学质量报告",
                                 "url": "https://jwc.njupt.edu.cn/", "score": 1.0,
                                 "category": "本科教学"}],
                    "insufficient": False, "top_score": 1.0, "structured": True}
    except Exception:  # noqa: BLE001
        # 不再静默：结构化数据缺失/损坏曾导致四类计算题整条链路无声失效
        log.exception("结构化路径异常，已回退通用 RAG：query=%s", (query or "")[:40])
        return None
    return None
