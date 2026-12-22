# -*- coding: utf-8 -*-
"""测试与评估模块。

- 测试集：tests/testset.json，每项含 question / gold / source_urls / keywords；
- 检索质量：Recall@k、命中率（期望来源 URL 是否被检索到）；
- 答案质量：精确匹配、分词 F1、关键词覆盖率；
- 对照实验：无检索(纯 LLM) vs 仅BM25 vs 仅稠密 vs 混合RAG。
"""
import os
import re
import json
import time
from collections import defaultdict

from .retriever import tokenize

_DIGIT_RE = re.compile(r"\d+(?:\.\d+)?")


def load_testset(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def token_f1(gold: str, pred: str):
    g = set(tokenize(gold))
    p = set(tokenize(pred))
    if not g or not p:
        return 0.0
    inter = g & p
    prec = len(inter) / len(p)
    rec = len(inter) / len(g)
    return 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0


def exact_match(gold: str, pred: str):
    return 1.0 if gold.strip() == pred.strip() else 0.0


def keyword_coverage(keywords, answer: str):
    if not keywords:
        return 1.0
    hit = sum(1 for kw in keywords if kw in answer)
    return hit / len(keywords)


def number_match(gold: str, pred: str):
    """答案中的关键数字是否一致（对数值型问题尤其重要）。"""
    g = set(_DIGIT_RE.findall(gold))
    p = set(_DIGIT_RE.findall(pred))
    if not g:
        return None  # 无数字，不参与
    return len(g & p) / len(g)


_REFUSE_RE = re.compile(r"无法回答|暂无法|资料不足|超出.{0,6}范围|未找到|无法确定|未明确")


def is_refusal(text: str) -> bool:
    """判断生成结果是否为“信息不足/拒答”话术。"""
    return bool(_REFUSE_RE.search(text or ""))


def _norm_url(u):
    return (u or "").replace("https://", "http://")


def _source_hit(sources, expected_urls, k):
    got = {_norm_url(s.get("url", "")) for s in sources[:k]}
    exp = {_norm_url(u) for u in expected_urls}
    return any(u in got for u in exp) if exp else None


def evaluate(pipeline, testset, retriever_top_k=None, progress=None, max_tokens=None):
    """对单个流水线做评估，返回逐题结果与汇总指标。

    max_tokens: 限制生成长度以提速（评估答案通常很短；None 用默认）。
    """
    rows = []
    agg = defaultdict(list)
    for i, item in enumerate(testset):
        if progress:
            progress(i, len(testset), item.get("question", ""))
        q = item["question"]
        gold = item.get("gold", "")
        src_urls = item.get("source_urls", [])
        keywords = item.get("keywords", [])

        t0 = time.time()
        res = pipeline.answer(q, top_k=retriever_top_k, max_tokens=max_tokens)
        elapsed = time.time() - t0
        pred = res.get("answer", "")
        sources = res.get("sources", [])

        hit = _source_hit(sources, src_urls, k=config_K(retriever_top_k))
        row = {
            "id": i, "question": q, "gold": gold, "pred": pred,
            "exact": exact_match(gold, pred),
            "f1": token_f1(gold, pred),
            "kw_cov": keyword_coverage(keywords, pred),
            "num_match": number_match(gold, pred),
            "source_hit": hit,
            "insufficient": res.get("insufficient", False),
            "refused": is_refusal(pred),
            "top_score": res.get("top_score", 0.0),
            "elapsed": round(elapsed, 2),
            "sources": sources,
        }
        rows.append(row)
        # 负样本（无期望来源）：验证系统是否正确识别“信息不足”（阈值短路 或 拒答话术）
        is_negative = not src_urls
        if is_negative:
            ok = res.get("insufficient", False) or is_refusal(pred)
            agg["insufficient"].append(1.0 if ok else 0.0)
        else:
            agg["exact"].append(row["exact"])
            agg["f1"].append(row["f1"])
            agg["kw_cov"].append(row["kw_cov"])
            if hit is not None:
                agg["source_hit"].append(1.0 if hit else 0.0)
            if row["num_match"] is not None:
                agg["num_match"].append(row["num_match"])

    summary = {k: round(sum(v) / len(v), 4) if v else 0.0 for k, v in agg.items()}
    summary["count"] = len(rows)
    return {"summary": summary, "rows": rows}


def config_K(top_k=None):
    import config
    return top_k or config.RETRIEVE_TOP_K


def run_comparison(retriever, llm, testset, out_dir=None, max_tokens=None):
    """对照实验：无检索 / 仅BM25 / 仅稠密 / 混合RAG。"""
    from .rag import RAGPipeline, build_context, SYSTEM_PROMPT

    out_dir = out_dir or (__import__("config").REPORT_DIR)
    os.makedirs(out_dir, exist_ok=True)

    results = {}
    # 为每个问题准备统一记录
    per_q = []
    for i, item in enumerate(testset):
        q, gold = item["question"], item.get("gold", "")
        src_urls = item.get("source_urls", [])
        keywords = item.get("keywords", [])
        rec = {"id": i, "question": q, "gold": gold}

        # (a) 无检索
        t0 = time.time()
        ans_norag = llm.generate(SYSTEM_PROMPT, f"【问题】\n{q}", max_tokens=max_tokens)
        rec["norag"] = {"answer": _clean(ans_norag), "elapsed": round(time.time() - t0, 2)}
        rec["norag"]["f1"] = round(token_f1(gold, rec["norag"]["answer"]), 4)

        # (b) 仅 BM25
        rec["bm25"] = _retrieve_mode(retriever, q, mode="bm25", src_urls=src_urls)

        # (c) 仅稠密
        rec["dense"] = _retrieve_mode(retriever, q, mode="dense", src_urls=src_urls)

        # (d) 混合 RAG（完整）
        t0 = time.time()
        full = RAGPipeline(retriever, llm).answer(q, max_tokens=max_tokens)
        rec["hybrid"] = {
            "answer": _clean(full["answer"]),
            "elapsed": round(time.time() - t0, 2),
            "source_hit": _source_hit(full["sources"], src_urls, config_K()),
            "sources": full["sources"],
        }
        rec["hybrid"]["f1"] = round(token_f1(gold, rec["hybrid"]["answer"]), 4)
        rec["hybrid"]["kw_cov"] = round(keyword_coverage(keywords, rec["hybrid"]["answer"]), 4)
        per_q.append(rec)

    # 汇总
    summary = {}
    for mode in ("norag", "bm25", "dense", "hybrid"):
        f1s = [r[mode]["f1"] for r in per_q if r[mode].get("f1") is not None]
        hits = [r[mode]["source_hit"] for r in per_q if r[mode].get("source_hit") is not None]
        summary[mode] = {
            "f1_avg": round(sum(f1s) / len(f1s), 4) if f1s else 0.0,
            "source_hit_avg": round(sum(hits) / len(hits), 4) if hits else 0.0,
        }
    results = {"summary": summary, "rows": per_q}
    with open(os.path.join(out_dir, "comparison.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    return results


def _retrieve_mode(retriever, q, mode, src_urls):
    """仅用某一检索通道命中来源的评估。"""
    import numpy as np
    top_k = config_K()
    if mode == "bm25":
        qt = tokenize(q)
        scores = retriever.bm25.scores(qt)
        order = np.argsort(-scores)[:top_k]
        got = [retriever.docs[i].get("url", "") for i in order]
    else:  # dense
        got = []
        if retriever.faiss_index is not None and retriever.emb is not None:
            qv = retriever.emb.encode_queries([q])[0:1]
            _, idx = retriever.faiss_index.search(qv, top_k)
            got = [retriever.docs[i].get("url", "") for i in idx[0]]
    hit = any(_norm_url(u) in {_norm_url(g) for g in got} for u in src_urls) if src_urls else None
    return {"source_hit": hit, "f1": None, "sources": got}


def _clean(s):
    import re as _re
    return _re.sub(r"<think>.*?</think>", "", s or "", flags=_re.DOTALL).strip()


def export_excel(result, path, comparison=None, meta=None):
    """把评估结果导出为 Excel（汇总 / 逐题结果 / 对照实验 / 说明）。

    result: {"summary": {...}, "rows": [...]}，即 evaluate() 的返回值。
    comparison: run_comparison() 的 summary（mode -> {f1_avg, source_hit_avg}）或完整结果。
    meta: 额外元信息（测试集、索引、生成时间等），写入汇总页。
    """
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
        from openpyxl.utils import get_column_letter
    except ImportError as e:
        raise RuntimeError("导出 Excel 需要 openpyxl，请先安装：pip install openpyxl") from e

    summary = (result or {}).get("summary") or {}
    rows = (result or {}).get("rows") or []
    meta = dict(meta or {})
    if comparison and isinstance(comparison, dict) and "summary" in comparison:
        comparison = comparison.get("summary") or {}

    if not path.lower().endswith(".xlsx"):
        path += ".xlsx"
    path = os.path.abspath(path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)

    # ---------- 样式 ----------
    title_font = Font(name="微软雅黑", size=14, bold=True, color="1F4E79")
    header_font = Font(name="微软雅黑", size=10, bold=True, color="FFFFFF")
    body_font = Font(name="微软雅黑", size=10)
    note_font = Font(name="微软雅黑", size=9, color="555555")
    header_fill = PatternFill("solid", fgColor="1F4E79")
    alt_fill = PatternFill("solid", fgColor="EAF1F8")
    thin = Side(style="thin", color="B7C9DB")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    left = Alignment(horizontal="left", vertical="top", wrap_text=True)

    def style_header(ws, row_idx, ncols):
        for c in range(1, ncols + 1):
            cell = ws.cell(row=row_idx, column=c)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = center
            cell.border = border

    def style_body(ws, r1, r2, ncols, wrap_cols=()):
        for r in range(r1, r2 + 1):
            for c in range(1, ncols + 1):
                cell = ws.cell(row=r, column=c)
                cell.font = body_font
                cell.border = border
                cell.alignment = left if c in wrap_cols else center
                if r % 2 == 0:
                    cell.fill = alt_fill

    def set_widths(ws, widths):
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = w

    wb = Workbook()

    # ---------- 1. 汇总 ----------
    ws = wb.active
    ws.title = "汇总"
    ws.sheet_view.showGridLines = False
    ws.merge_cells("A1:C1")
    ws["A1"] = "南京邮电大学校园信息 RAG · 测试评估汇总"
    ws["A1"].font = title_font
    ws["A1"].alignment = center
    ws.row_dimensions[1].height = 28

    meta_rows = [
        ("生成时间", meta.get("生成时间", time.strftime("%Y-%m-%d %H:%M:%S"))),
        ("测试集", meta.get("测试集", "tests/testset.json（16 题）")),
        ("样本数", meta.get("样本数", summary.get("count", len(rows)))),
        ("索引", meta.get("索引", meta.get("index", "—"))),
        ("模型", meta.get("模型", "Qwen3-0.6B Q8_0 + bge-small-zh-v1.5")),
    ]
    r = 3
    for k, v in meta_rows:
        ws.cell(row=r, column=1, value=k).font = body_font
        ws.cell(row=r, column=1).font = Font(name="微软雅黑", size=10, bold=True)
        ws.cell(row=r, column=2, value=v).font = body_font
        ws.merge_cells(start_row=r, start_column=2, end_row=r, end_column=3)
        ws.cell(row=r, column=2).alignment = left
        r += 1

    r += 1
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=3)
    ws.cell(row=r, column=1, value="主评估指标（混合 RAG）").font = Font(
        name="微软雅黑", size=11, bold=True, color="1F4E79")
    r += 1
    header_row = r
    for c, h in enumerate(["指标", "数值", "说明"], 1):
        ws.cell(row=r, column=c, value=h)
    style_header(ws, r, 3)
    r += 1

    labels = {
        "exact": ("精确匹配（逐字）", "完整句子与短语参考答案逐字一致；通常为 0，仅作参考"),
        "f1": ("分词 F1", "jieba 分词后的 token F1；短语参考答案会压低该值"),
        "kw_cov": ("关键词覆盖率", "参考答案关键词在生成答案中的覆盖比例"),
        "source_hit": ("来源命中率", "期望来源 URL 是否进入 Top-K；仅统计有标注来源的题"),
        "num_match": ("数字匹配率", "关键数字与参考答案一致的比例；仅统计数值题"),
        "insufficient": ("信息不足/拒答比例", "返回“暂无法回答”或判定信息不足的比例"),
        "count": ("样本数", "参与评估的题目数"),
    }
    order = ["exact", "f1", "kw_cov", "source_hit", "num_match", "insufficient", "count"]
    used = set()
    for k in order:
        if k not in summary:
            continue
        used.add(k)
        name, note = labels.get(k, (k, ""))
        ws.cell(row=r, column=1, value=name)
        v = summary.get(k)
        ws.cell(row=r, column=2, value=v)
        ws.cell(row=r, column=3, value=note)
        if isinstance(v, float):
            ws.cell(row=r, column=2).number_format = "0.0000"
        r += 1
    for k, v in summary.items():
        if k in used:
            continue
        ws.cell(row=r, column=1, value=k)
        ws.cell(row=r, column=2, value=v)
        ws.cell(row=r, column=3, value="")
        r += 1
    style_body(ws, header_row + 1, r - 1, 3, wrap_cols=(3,))
    set_widths(ws, [24, 14, 62])

    # ---------- 2. 逐题结果 ----------
    ws2 = wb.create_sheet("逐题结果")
    ws2.sheet_view.showGridLines = False
    headers = ["序号", "问题", "参考答案", "生成答案", "精确匹配", "分词F1",
               "关键词覆盖", "数字匹配", "来源命中", "信息不足", "拒答",
               "Top1分数", "耗时(s)", "来源数", "来源"]
    for c, h in enumerate(headers, 1):
        ws2.cell(row=1, column=c, value=h)
    style_header(ws2, 1, len(headers))

    def fmt(v):
        if v is None:
            return "—"
        if isinstance(v, bool):
            return "是" if v else "否"
        if isinstance(v, float):
            return round(v, 4)
        return v

    def hit_text(v):
        if v is None:
            return "—"
        return "命中" if v else "未命中"

    for i, row in enumerate(rows, 2):
        srcs = row.get("sources") or []
        src_text = "\n".join(
            f"[{s.get('id', j + 1)}] {s.get('title', '')}\n{s.get('url', '')}"
            for j, s in enumerate(srcs)
        )
        vals = [
            row.get("id", i - 1), row.get("question", ""), row.get("gold", ""),
            row.get("pred", ""), fmt(row.get("exact")), fmt(row.get("f1")),
            fmt(row.get("kw_cov")), fmt(row.get("num_match")),
            hit_text(row.get("source_hit")), fmt(row.get("insufficient")),
            fmt(row.get("refused")), fmt(row.get("top_score")),
            fmt(row.get("elapsed")), len(srcs), src_text,
        ]
        for c, v in enumerate(vals, 1):
            ws2.cell(row=i, column=c, value=v)
    style_body(ws2, 2, max(2, len(rows) + 1), len(headers), wrap_cols=(2, 3, 4, 15))
    set_widths(ws2, [6, 34, 26, 52, 10, 9, 10, 10, 10, 9, 8, 10, 9, 8, 52])
    ws2.freeze_panes = "A2"
    if rows:
        ws2.auto_filter.ref = f"A1:O{len(rows) + 1}"
    for r in range(2, len(rows) + 2):
        ws2.row_dimensions[r].height = 46

    # ---------- 3. 对照实验 ----------
    if comparison:
        ws3 = wb.create_sheet("对照实验")
        ws3.sheet_view.showGridLines = False
        for c, h in enumerate(["方案", "分词F1均值", "来源命中率", "说明"], 1):
            ws3.cell(row=1, column=c, value=h)
        style_header(ws3, 1, 4)
        names = {"norag": "无检索（纯 LLM）", "bm25": "仅 BM25",
                 "dense": "仅稠密向量", "hybrid": "混合 RAG"}
        notes = {"norag": "不使用检索，仅模型自身知识", "bm25": "仅词法召回",
                 "dense": "仅 bge 向量召回", "hybrid": "BM25 + bge 加权融合"}
        for i, (k, v) in enumerate(comparison.items(), 2):
            ws3.cell(row=i, column=1, value=names.get(k, k))
            ws3.cell(row=i, column=2, value=v.get("f1_avg"))
            ws3.cell(row=i, column=3, value=v.get("source_hit_avg"))
            ws3.cell(row=i, column=4, value=notes.get(k, ""))
            ws3.cell(row=i, column=2).number_format = "0.0000"
            ws3.cell(row=i, column=3).number_format = "0.0000"
        style_body(ws3, 2, len(comparison) + 1, 4, wrap_cols=(4,))
        set_widths(ws3, [22, 14, 14, 40])

    # ---------- 4. 说明 ----------
    ws4 = wb.create_sheet("说明")
    ws4.sheet_view.showGridLines = False
    ws4.merge_cells("A1:D1")
    ws4["A1"] = "指标口径与使用说明"
    ws4["A1"].font = title_font
    ws4["A1"].alignment = center
    notes = [
        "1. 本工作簿由测试评估模块导出，用于最终报告表格引用；数据随评估运行时间变化。",
        "2. 精确匹配（exact）为 0 通常不是答案错误：测试集参考答案是短语，系统输出完整句子，逐字匹配不适用。",
        "3. 分词 F1 同样受短语/长句差异影响，应结合关键词覆盖率、来源命中率、数字匹配率解读。",
        "4. 来源命中率仅统计测试集中标注了期望来源的题目；未标注来源的题记为“—”。",
        "5. 数字匹配率仅统计有明确数字参考答案的题目；无数值题记为“—”。",
        "6. 本项目正式测试集为 tests/testset.json 的 16 题；20 题抽样是资料可支撑性核对，不是正式测试集。",
        "7. 未做统计显著性检验，样本量较小，结论只具有趋势意义。",
    ]
    for i, line in enumerate(notes, 3):
        ws4.merge_cells(start_row=i, start_column=1, end_row=i, end_column=4)
        cell = ws4.cell(row=i, column=1, value=line)
        cell.font = body_font if i != 3 else note_font
        cell.alignment = left
        ws4.row_dimensions[i].height = 30
    set_widths(ws4, [18, 18, 18, 18])

    wb.save(path)
    return path


if __name__ == "__main__":
    print("评估模块：请通过 scripts/run_eval.py 运行")
