# -*- coding: utf-8 -*-
"""确定性问答路径：查表 / 计算 / 学校级指标正则取数。

这些能力在 API 模型下依然更快、更可溯源，因此原样保留；由 RAGService（唯一业务
实现，及委托它的 RAGPipeline 兼容门面）在检索/生成之前优先调用。

来源统一带 domain / level（L1 学校官网 > L2 考试院 > L3 阳光高考 > L4 新职业网），
缺失数据返回 missing 语义而不是静默回退。
"""
from __future__ import annotations

from urllib.parse import urlparse

from app.core.logging import get_logger

log = get_logger(__name__)


def _level_of(url: str) -> str:
    host = (urlparse(url or "").hostname or "").lower()
    if host.endswith("njupt.edu.cn"):
        return "L1"
    if host.endswith("jseea.cn"):
        return "L2"
    if host.endswith("chsi.com.cn"):
        return "L3"
    if host.endswith("ncss.cn"):
        return "L4"
    return "L5"


def _source(title: str, url: str, category: str) -> dict:
    host = (urlparse(url or "").hostname or "").lower()
    return {"id": 1, "title": title, "url": url, "score": 1.0,
            "category": category, "domain": host, "level": _level_of(url)}


def _hit(answer: str, sources: list, insufficient: bool = False, **extra) -> dict:
    out = {"answer": answer, "sources": sources, "insufficient": insufficient,
           "top_score": 1.0, "structured": True}
    out.update(extra)
    return out


def structured_status() -> dict:
    """结构化数据可用性快照（/health 展示，缺数据要能一眼看见）。"""
    from src.structured import structured_status as _status
    try:
        return _status()
    except Exception as exc:  # noqa: BLE001
        log.exception("structured_status 异常")
        return {"error": str(exc)[:120], "missing": [], "last_error": str(exc)[:120]}


def structured_answer(query: str) -> dict | None:
    """命中即返回 {answer, sources, ...}；未命中或数据缺失返回 None。"""
    try:
        from src.rag import _prov_tail, school_fact
        from src.structured import (area_share, college_compare, ensure_fresh, fee_calc,
                                    format_area, format_college, format_compare, format_fee,
                                    format_list, format_lookup, format_meta,
                                    format_plan, format_sum, format_summary,
                                    format_teacher, format_total, format_weighted,
                                    plan_sum, score_summary, source_url, table_compare,
                                    table_list, table_lookup, table_meta, table_sum,
                                    table_total, table_weighted_compare, teacher_ratio)

        # 后台重建结构化数据后无需重启：检测到文件变化即清空进程内缓存
        ensure_fresh()

        def _req(years) -> str:
            ys = sorted(int(y) for y in (years or []))
            return f"{ys[0]}-{ys[-1]}" if len(ys) > 1 else (str(ys[0]) if ys else "")

        # 教师折算/生师比优先于 school_fact：问“质量报告里的专任教师”时
        # 应取报告口径（2318），而不是学校简介的当前值（2500余人）
        ht = teacher_ratio(query)
        if ht:
            url = ht.get("source_url") or "https://jwc.njupt.edu.cn/"
            title = "2023-2024学年本科教学质量报告"
            if ht.get("mode") == "missing":
                dy = str(ht.get("year") or "2023-2024")
                req = _req(ht.get("requested"))
                return _hit(
                    f"资料目前仅收录 {dy} 学年本科教学质量报告，未收录 {req} 学年的"
                    "专任/外聘/折合教师及生师比数据，无法按该学年作答；"
                    "为避免用其他学年数据替代，本条不作推算。",
                    [_source(title, url, "本科教学")], insufficient=True)
            return _hit(format_teacher(ht) + _prov_tail(title, "按专任/外聘/折合教师计算"),
                        [_source(title, url, "本科教学")])

        # 学院口径对比（两院本科/研究生规模、占全校在校生比例）：优先于 school_fact 的“在校生”
        hc = college_compare(query)
        if hc:
            sources = []
            for i, d in enumerate(hc["details"], 1):
                s = _source(f"{d['college']}学院简介", d["source_url"], "学院概况")
                s["id"] = i
                sources.append(s)
            return _hit(format_college(hc) + _prov_tail("学院简介", "按各学院简介口径"),
                        sources)

        sf = school_fact(query)
        if sf:
            if "办学性质" in sf:
                src_url, src_title = "https://zs.njupt.edu.cn/2562/list.htm", "普通本科招生章程"
            elif any(k in query for k in ("电话", "地址", "联系方式")):
                src_url, src_title = "https://zs.njupt.edu.cn/", "本科招生网"
            else:
                src_url, src_title = "http://www.njupt.edu.cn/17220/list.htm", "学校简介"
            sources = [_source(src_title, src_url, "学校概况")]
            if "在校生" in sf:
                sources.append(_source("2023-2024学年本科教学质量报告",
                                       "https://jwc.njupt.edu.cn/2025/1229/c1770a295517/page.htm",
                                       "本科教学"))
                sources[1]["id"] = 2
            return _hit(sf + _prov_tail(src_title, "数据截至该页面发布时"), sources)

        # 字段守卫：问“各学院人数/在校生/2023级人数”时不得用录取表（录取人数口径）冒充
        import re as _re
        asks_enrollment = bool(_re.search(
            r"(各学院|分学院|每个学院|在校生|在校人数|年级人数|20\d{2}\s*[级届])", query)) \
            and not _re.search(r"录取|招生|分数|计划", query)
        if asks_enrollment:
            return None

        # 跨年对比（2026 相比 2025 降低多少分）与加权/简单平均差：先于单表单值查表
        hcmp = table_compare(query)
        if hcmp:
            sources = [_source(t["title"], t["url"], "招生数据") for t in hcmp["tables"]]
            for i, s in enumerate(sources, 1):
                s["id"] = i
            return _hit(format_compare(hcmp) + _prov_tail(
                "；".join(t["title"] for t in hcmp["tables"]), "按省份/年份/专业对比"),
                sources)
        hw = table_weighted_compare(query)
        if hw:
            return _hit(format_weighted(hw) + _prov_tail(hw["source_title"], "按录取人数加权"),
                        [_source(hw["source_title"], hw["source_url"], "招生数据")])

        hit = table_lookup(query)
        if hit:
            url = hit.get("source_url") or source_url(hit.get("source", ""))
            title = hit.get("source_title") or f"录取分数统计表（{hit.get('sheet', '')}）"
            if hit.get("missing"):
                title = "各专业录取分数统计表"
            return _hit(format_lookup(hit) + _prov_tail(title, "按省份/年份/批次/专业统计"),
                        [_source(title, url, "招生数据")],
                        insufficient=bool(hit.get("missing")))

        hm = table_meta(query)
        if hm:
            url = "https://zs.njupt.edu.cn/2562/list.htm"
            return _hit(format_meta(hm) + _prov_tail("各专业录取分数统计表", "覆盖范围见答案"),
                        [_source("各专业录取分数统计表", url, "招生数据")],
                        insufficient=bool(hm.get("missing")))

        hs = table_sum(query)
        if hs:
            url = hs.get("source_url") or source_url(hs.get("source", ""))
            title = hs.get("source_title") or f"录取分数统计（{hs['sheet']}）"
            return _hit(format_sum(hs) + _prov_tail(title, "按选科/专业统计"),
                        [_source(title, url, "招生数据")])

        ht2 = table_total(query)
        if ht2:
            url = ht2.get("source_url") or source_url(ht2.get("source", ""))
            title = ht2.get("source_title") or "各专业录取分数统计表"
            scope = (f"{ht2['province']}省" if ht2.get("province")
                     else f"{ht2['sheets']} 个省份")
            return _hit(format_total(ht2) + _prov_tail(title, f"按{scope}汇总"),
                        [_source(title, url, "招生数据")])

        hl = table_list(query)
        if hl:
            if hl.get("missing"):
                title, scope = "各专业录取分数统计表", "覆盖范围见答案"
                url = ""
            else:
                title = hl.get("source_title") or f"录取分数统计（{hl['sheet']}）"
                scope = "按专业列出最低分"
                url = hl.get("source_url") or source_url(hl.get("source", ""))
            return _hit(format_list(hl) + _prov_tail(title, scope),
                        [_source(title, url, "招生数据")],
                        insufficient=bool(hl.get("missing")))

        hsum = score_summary(query)
        if hsum:
            url = hsum.get("source_url") or source_url(hsum.get("source", ""))
            title = hsum.get("source_title") or f"录取分数统计（{hsum.get('province', '')}）"
            if hsum.get("missing"):
                title = "各专业录取分数统计表"
            return _hit(format_summary(hsum) + _prov_tail(title, "按省份/科类/批次统计最低分"),
                        [_source(title, url, "招生数据")],
                        insufficient=bool(hsum.get("missing")))

        hp = plan_sum(query)
        if hp:
            url = hp.get("source_url") or "https://zs.njupt.edu.cn/_t151/2026/0428/c2585a301108/page.htm"
            title = f"南京邮电大学{hp.get('year', 2026)}年综合评价招生简章"
            if hp.get("missing"):
                dy = hp.get("year", 2026)
                return _hit(
                    f"资料目前仅收录 {dy} 年综合评价招生简章的计划数据，未收录 "
                    f"{_req(hp.get('requested'))} 年的综合评价招生计划，无法按该年份作答。",
                    [_source(f"{dy}年综合评价招生简章", url, "招生")], insufficient=True)
            return _hit(format_plan(hp) + _prov_tail(title, "按首选/再选科目筛选"),
                        [_source(title, url, "招生")])

        hf = fee_calc(query)
        if hf:
            url = "https://zs.njupt.edu.cn/2562/list.htm"
            title = "南京邮电大学2026年普通本科招生章程"
            if hf.get("kind") == "missing":
                dy = hf.get("year", 2026)
                return _hit(
                    f"资料目前仅收录 {dy} 年普通本科招生章程的收费标准（学费/住宿费），"
                    f"未收录 {_req(hf.get('requested'))} 年的收费标准，无法按该年份作答。",
                    [_source(f"南京邮电大学{dy}年普通本科招生章程", url, "招生")],
                    insufficient=True)
            return _hit(format_fee(hf) + _prov_tail(title, "按章程收费标准计算"),
                        [_source(title, url, "招生")])

        ha = area_share(query)
        if ha:
            url = ha.get("source_url") or "https://jwc.njupt.edu.cn/"
            title = "2023-2024学年本科教学质量报告 表3-2"
            if ha.get("missing"):
                dy = ha.get("year", 2024)
                return _hit(
                    f"资料目前仅收录 {dy} 学年本科教学质量报告的实验教学中心面积，"
                    f"未收录 {_req(ha.get('requested'))} 学年的数据，无法按该学年作答。",
                    [_source(title, url, "本科教学")], insufficient=True)
            return _hit(format_area(ha) + _prov_tail(title, "面积口径见原表"),
                        [_source(title, url, "本科教学")])
    except Exception:  # noqa: BLE001
        # 不再静默：结构化数据缺失/损坏曾导致四类计算题整条链路无声失效
        log.exception("结构化路径异常，已回退通用 RAG：query=%s", (query or "")[:40])
        try:
            from src.structured import _record_error
            _record_error(f"structured_answer 异常：query={(query or '')[:40]}")
        except Exception:  # noqa: BLE001
            pass
        return None
    return None