# -*- coding: utf-8 -*-
"""测试与评估模块（Web 评估页与 CLI 共用同一套指标口径）。

- 测试集：tests/testset.json，每项含 question / gold / source_urls / keywords；
  可选字段：expect（可接受要点组，组内全部命中即算 OK）、forbid（禁用词，命中即 WRONG）、
  gap_ok（资料缺口题，如实说明未收录即判 GAP）、source_aliases（同文档别名 URL）。
- 主指标：OK 率（OK / GAP / WRONG 三分判定，与 ``scripts/eval_suite.py`` 对齐），
  辅助指标：数字匹配 num_match、来源命中 source_hit。
- 检索/引用/速度护栏指标（本轮采用）：
  * Context Recall / Context Precision：最终送入生成的上下文块对期望要点词的覆盖比例
    与相关块（来源命中或含要点词）占比，作为提示词与上下文收缩的“零退化”护栏；
  * 引用编号一致性 cite_ok：答案中 ``[n]`` 全部指向来源表有效编号，且上下文块的
    cite_id 与 build_context 来源编号一一对应（同一 URL 多块共用同一编号）；
  * TTFT：首 token 时延（ms），汇总 P50 / P95，用于验证质量不退化前提下的速度改善。
  * 要点完整率 keypoint_cov：参考答案要点（keywords）在答案中的覆盖比例（连续分，
    与三分判定互补，观察“答对但漏要点 / 部分覆盖”）；
  * 数值幻觉率 halluc_rate：答案中既不在上下文（文本+标题）、也不在问题与参考答案里
    的数字占比（无依据数字，仅统计走检索生成且含数字的题目）。
  * 结构化直答、已知资料缺口等未经过检索/生成的路径不计入对应指标分母。
- 来源命中：优先取答案中 ``[n]`` 引用对应的来源（sources[n-1]）比对期望集合，
  无引用时回退全部来源；URL 归一化（协议/大小写/www./尾斜杠/查询串），
  期望集合由 source_urls + source_aliases 组成，不做模糊猜测。
"""
import os
import re
import json
import time
from collections import defaultdict
from decimal import Decimal, InvalidOperation

_DIGIT_RE = re.compile(r"\d+(?:\.\d+)?")

VERDICTS = ("OK", "GAP", "WRONG")


def load_testset(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _norm_text(s: str) -> str:
    """判定用文本归一化：全角标点转半角、去掉空白，避免“6：00 / 6:00”这类差异误判。"""
    t = (s or "")
    for a, b in (("：", ":"), ("，", ","), ("、", ","), ("（", "("), ("）", ")"),
                 ("；", ";"), ("％", "%"), ("—", "-"), ("－", "-"), ("～", "-")):
        t = t.replace(a, b)
    return re.sub(r"\s+", "", t)


def keyword_coverage(keywords, answer: str):
    """参考答案关键词在生成答案中的覆盖比例（空关键词按 1 计）。"""
    if not keywords:
        return 1.0
    t = _norm_text(answer)
    hit = sum(1 for kw in keywords if _norm_text(kw) in t)
    return hit / len(keywords)


def number_match(gold: str, pred: str):
    """答案中的关键数字是否一致（对数值型问题尤其重要）；gold 无数字返回 None。"""
    g = set(_DIGIT_RE.findall(gold or ""))
    p = set(_DIGIT_RE.findall(pred or ""))
    if not g:
        return None
    return len(g & p) / len(g)


# ---------------------------------------------------------------- 要点完整率 / 数值幻觉率
def keypoint_coverage(item: dict, answer: str):
    """要点完整率：期望要点（keywords，或 expect 要点组）在答案中的覆盖比例。

    与 verdict 的分工：verdict 是整题通过/不通过（命中任一要点组即 OK）；要点完整率
    是连续分，用来观察“答对了但漏掉部分要点 / 部分覆盖”的退化。资料缺口题
    （gap_ok）不适用 → None，不进分母。
    """
    if item.get("gap_ok"):
        return None
    text = _norm_text(answer)
    kws = [_norm_text(k) for k in (item.get("keywords") or []) if k]
    if kws:
        return round(sum(1 for k in kws if k in text) / len(kws), 4)
    expect = item.get("expect") or []
    if expect:
        hit = sum(1 for g in expect if all(_norm_text(k) in text for k in g))
        return round(hit / len(expect), 4)
    return None


def _canon_num(raw: str) -> str | None:
    """数值归一化：去千分位、去尾随 0（1.80→1.8，6.00→6）。"""
    try:
        d = Decimal(str(raw).replace(",", ""))
    except (InvalidOperation, ValueError):
        return None
    s = format(d.normalize(), "f")
    return s


def number_tokens(text: str) -> set[str]:
    """抽取文本中的数值 token（归一化），并展开“X万 / X亿”。"""
    out: set[str] = set()
    for m in re.finditer(r"(\d+(?:,\d{3})*(?:\.\d+)?)\s*(万|亿)?", text or ""):
        base = _canon_num(m.group(1))
        if base is None:
            continue
        out.add(base)
        unit = m.group(2)
        try:
            if unit == "万":
                out.add(_canon_num(str(Decimal(base) * 10000)))
            elif unit == "亿":
                out.add(_canon_num(str(Decimal(base) * 100000000)))
        except (InvalidOperation, ValueError):
            continue
    return {t for t in out if t}


def numeric_hallucination(item: dict, answer: str, contexts,
                          applicable: bool = True) -> dict:
    """数值幻觉：答案中既不在上下文/问题、也不在参考答案里的数字。

    - contexts 为 None 或 applicable=False（结构化直答、多子问合并、已知缺口、缓存等
      未走单次检索生成的路径）→ 各指标 None；
    - 先剥离答案中的引用标注 ``[n]``，避免把角标数字当作幻觉；
    - 参考答案（gold）中的数字视为“可核对的正确派生值”（如四年合计 31520），不计幻觉；
    - 出现在上下文但不是正确答案的数字（选错数）由 verdict / num_match 负责，不计幻觉；
    - 仅统计答案中的数值 token，答案不含数字时 num_total=0、halluc_rate=None。
    """
    empty = {"num_total": None, "num_halluc": None,
             "halluc_rate": None, "halluc_nums": []}
    if contexts is None or not applicable:
        return empty
    tokens = number_tokens(_CITE_RE.sub("", answer or ""))
    if not tokens:
        return {"num_total": 0, "num_halluc": 0,
                "halluc_rate": None, "halluc_nums": []}
    evidence = number_tokens(item.get("question") or "") \
        | number_tokens(item.get("gold") or "")
    for c in (contexts or []):
        if isinstance(c, dict):
            evidence |= number_tokens((c.get("text") or "") + " " + (c.get("title") or ""))
    bad = sorted(tokens - evidence, key=lambda x: (len(x), x))
    return {"num_total": len(tokens), "num_halluc": len(bad),
            "halluc_rate": round(len(bad) / len(tokens), 4),
            "halluc_nums": bad}


_REFUSE_RE = re.compile(r"无法回答|暂无法|资料不足|超出.{0,6}范围|未找到|无法确定|未明确")


def is_refusal(text: str) -> bool:
    """判断生成结果是否为“信息不足/拒答”话术。"""
    return bool(_REFUSE_RE.search(text or ""))


# ---------------------------------------------------------------- 来源命中
def normalize_url(u: str) -> str:
    """URL 归一化：忽略协议、大小写、www. 前缀、尾斜杠、查询串与锚点。"""
    u = (u or "").strip()
    if not u:
        return ""
    u = u.split("#", 1)[0].split("?", 1)[0]
    m = re.match(r"^https?://([^/]+)(.*)$", u, re.I)
    if not m:
        return u.rstrip("/").lower()
    host = m.group(1).lower()
    if host.startswith("www."):
        host = host[4:]
    path = m.group(2).rstrip("/") or "/"
    return f"{host}{path}".lower()


_CITE_RE = re.compile(r"\[(\d{1,2})\]")


def cited_source_ids(answer: str) -> list[int]:
    """提取答案中的引用编号 ``[n]``（去重、升序）。"""
    return sorted({int(m.group(1)) for m in _CITE_RE.finditer(answer or "")})


def source_hit_detail(sources, expected, answer: str = "", aliases=None):
    """来源命中判定。期望来源为空 → 返回 None（不进分母）。

    优先用答案 ``[n]`` 指向的来源（与 build_context 的编号体系一致：同 URL 共用编号），
    答案没有引用编号时回退比较全部返回来源。
    """
    exp = {normalize_url(u) for u in list(expected or []) + list(aliases or []) if u}
    if not exp:
        return None
    by_id: dict[int, dict] = {}
    for i, s in enumerate(sources or []):
        try:
            sid = int(s.get("id", i + 1))
        except (TypeError, ValueError):
            sid = i + 1
        by_id[sid] = s
    cited = [i for i in cited_source_ids(answer) if i in by_id]
    if cited:
        pool = [by_id[i] for i in cited]
        basis = "cited"
    else:
        pool = list(sources or [])
        basis = "all"
    matched = [s.get("url") or "" for s in pool
               if normalize_url(s.get("url", "")) in exp]
    return {"hit": bool(matched), "basis": basis, "cited": cited,
            "matched": matched}


# ---------------------------------------------------------------- 引用/上下文指标
def _expected_urls(item: dict) -> set:
    urls = list(item.get("source_urls") or []) + list(item.get("source_aliases") or [])
    return {normalize_url(u) for u in urls if u}


def context_metrics(item: dict, contexts) -> dict:
    """上下文层指标：Context Recall / Context Precision（送入生成的上下文块）。

    contexts 为实际送入生成的上下文块（含 url/title/text）；None 表示该题未走
    “检索→组装上下文”的生成路径（结构化/已知缺口等），指标记 None 不进分母。
    相关块定义：URL 命中期望来源，或块正文/标题包含任一期望要点词（keywords）。
    """
    empty = {"ctx_recall": None, "ctx_precision": None,
             "ctx_chunks": None, "ctx_rel": None}
    if contexts is None or item.get("gap_ok"):
        return empty
    exp = _expected_urls(item)
    kws = [k for k in (item.get("keywords") or []) if k]
    chunks = [c for c in (contexts or []) if isinstance(c, dict)]
    if not exp and not kws:
        return empty
    texts = [_norm_text((c.get("text") or "") + " " + (c.get("title") or ""))
             for c in chunks]
    joined = "".join(texts)
    kw_norm = [_norm_text(k) for k in kws]

    def _relevant(idx: int) -> bool:
        c = chunks[idx]
        if exp and normalize_url(c.get("url", "")) in exp:
            return True
        t = texts[idx]
        return any(k in t for k in kw_norm)

    rel_idx = [i for i in range(len(chunks)) if _relevant(i)]
    recall = (sum(1 for k in kw_norm if k and k in joined) / len(kw_norm)) if kws else None
    precision = (len(rel_idx) / len(chunks)) if chunks else 0.0
    return {
        "ctx_recall": round(recall, 4) if recall is not None else None,
        "ctx_precision": round(precision, 4),
        "ctx_chunks": len(chunks),
        "ctx_rel": len(rel_idx),
    }


_CITE_PATHS = (None, "", "llm", "guidance", "multi", "cache", "policy", "compound")

# 数值幻觉只在“单次检索生成”路径上统计：结构化直答/数字抽取/多子问合并等的数字
# 来自结构化表或另一条上下文，不能与本次上下文比对（会误报）。
_HALLUC_PATHS = (None, "", "llm", "guidance", "policy", "compound")


def citation_metrics(answer: str, sources, contexts, applicable: bool = True) -> dict:
    """引用编号一致性（与 build_context 编号修复配套）。

    - cite_ok：答案中所有 ``[n]`` 均在来源表编号范围内，且送入上下文块的 cite_id
      全部对应有效来源编号（同一 URL 多块共用同一编号）；无引用且无上下文的路径
      记 None 不进分母。
    - applicable=False（结构化/数字抽取/缺口等不产生 [n] 引用的路径）→ 记 None，
      避免机械抽取答案拉低引用口径。
    """
    empty = {"cite_ok": None, "cite_total": 0, "cite_invalid": 0}
    if not applicable:
        return empty
    src_ids = []
    for i, s in enumerate(sources or []):
        try:
            sid = int(s.get("id", i + 1))
        except (TypeError, ValueError):
            sid = i + 1
        src_ids.append(sid)
    if not src_ids and contexts is None:
        return empty
    src_set = set(src_ids)
    citations = [int(m.group(1)) for m in _CITE_RE.finditer(answer or "")]
    cited = cited_source_ids(answer)
    invalid = [c for c in citations if c not in src_set] if src_set else list(citations)
    ctx_items = [c for c in (contexts or []) if isinstance(c, dict)]
    ctx_bad = 0
    for c in ctx_items:
        cid = c.get("cite_id")
        try:
            cid_int = int(cid) if cid is not None else None
        except (TypeError, ValueError):
            cid_int = None
        if cid_int is None:
            u = normalize_url(c.get("url", ""))
            cid_int = next((int(s.get("id", i + 1)) for i, s in enumerate(sources or [])
                            if normalize_url(s.get("url", "")) == u), None)
        if cid_int is None or cid_int not in src_set:
            ctx_bad += 1
    has_context = contexts is not None
    if citations or (has_context and ctx_items):
        cite_ok = (not invalid) and (not has_context or ctx_bad == 0) \
            and (bool(src_set) if cited else True)
    else:
        cite_ok = None
    return {"cite_ok": cite_ok, "cite_total": len(citations),
            "cite_invalid": len(invalid)}


# ---------------------------------------------------------------- 判定
def judge_answer(item: dict, answer: str, sources=None) -> dict:
    """OK / GAP / WRONG 三分判定。

    - WRONG：答案为空、命中 forbid、该答却拒答/声明资料不足、资料缺口题却给出肯定答复、
      或未命中可接受要点组；
    - GAP：gap_ok 题（资料确实缺失）如实说明未收录；
    - OK：其余命中要点组（或无 expect 时关键词覆盖 ≥ 0.6）的答案。
    """
    from .rag import is_insufficient_text

    text = (answer or "").strip()
    norm = _norm_text(text)
    gap_ok = bool(item.get("gap_ok"))
    expect = item.get("expect") or []
    forbid = [f for f in (item.get("forbid") or []) if f]
    refused = bool(is_insufficient_text(text)) if text else True
    forbidden_hit = any(_norm_text(f) in norm for f in forbid)

    if expect:
        hit = any(all(_norm_text(k) in norm for k in group) for group in expect)
    elif item.get("keywords"):
        hit = keyword_coverage(item["keywords"], text) >= 0.6
    else:
        hit = bool(text)

    if not text or forbidden_hit:
        verdict = "WRONG"
    elif refused:
        verdict = "GAP" if gap_ok else "WRONG"
    elif gap_ok and not expect:
        # 资料缺口题（无期望要点）：资料确无答案，非拒答即编造/偏题 → WRONG
        verdict = "WRONG"
    elif hit:
        verdict = "OK"
    else:
        verdict = "WRONG"
    return {"verdict": verdict, "hit": bool(hit), "refused": refused,
            "forbidden_hit": forbidden_hit}


def score_case(item: dict, pred: str, sources, contexts=None,
               ttft_ms: float | None = None, answer_path: str | None = None) -> dict:
    """单题全部指标（Web 评估与 CLI 共用）。

    contexts 为检索层上下文快照（见 ``RAGService.answer``）；旧流水线不提供时
    上下文/引用指标记 None，不影响回答层指标；ttft_ms 为首 token 时延（毫秒）；
    answer_path 用于圈定是否适用引用编号（结构化与机械抽取路径不产生 [n]）。
    """
    gold = item.get("gold", "")
    detail = judge_answer(item, pred, sources)
    src = source_hit_detail(sources, item.get("source_urls") or [], pred,
                            item.get("source_aliases") or [])
    top_score = 0.0
    if sources:
        try:
            top_score = round(float(sources[0].get("score", 0.0)), 4)
        except (TypeError, ValueError):
            top_score = 0.0
    ctx = context_metrics(item, contexts)
    cite = citation_metrics(pred, sources, contexts,
                            applicable=(answer_path in _CITE_PATHS))
    kp = keypoint_coverage(item, pred)
    hall = numeric_hallucination(item, pred, contexts,
                                 applicable=(answer_path in _HALLUC_PATHS))
    ttft = None
    try:
        if ttft_ms is not None and float(ttft_ms) > 0:
            ttft = round(float(ttft_ms), 1)
    except (TypeError, ValueError):
        ttft = None
    return {
        "verdict": detail["verdict"],
        "keypoint_cov": kp,
        "num_match": number_match(gold, pred),
        "source_hit": (src["hit"] if src else None),
        "source_basis": (src["basis"] if src else None),
        "cited": (src["cited"] if src else cited_source_ids(pred)),
        "refused": detail["refused"],
        "top_score": top_score,
        **ctx,
        **cite,
        **hall,
        "ttft_ms": ttft,
    }


def _percentile(vals: list[float], p: float) -> float:
    """最近秩法百分位（避免额外依赖 numpy）。"""
    if not vals:
        return 0.0
    s = sorted(vals)
    k = max(1, min(len(s), int(-(-p * len(s) // 1))))
    return round(s[k - 1], 1)


def summarize(metrics_list: list[dict], total: int | None = None) -> dict:
    """按指标列表汇总：三分判定 + 回答层/上下文层/引用/TTFT。"""
    total = len(metrics_list) if total is None else total
    n = len(metrics_list)
    agg = defaultdict(list)
    for m in metrics_list:
        agg["verdict"].append(m.get("verdict") or "WRONG")
        for key in ("keypoint_cov", "num_match", "source_hit",
                    "ctx_recall", "ctx_precision", "cite_ok"):
            v = m.get(key)
            if v is None:
                continue
            if isinstance(v, bool):
                v = 1.0 if v else 0.0
            try:
                agg[key].append(float(v))
            except (TypeError, ValueError):
                continue
    verdicts = agg["verdict"]
    denom = n or 1
    summary = {
        "ok_rate": round(sum(1 for v in verdicts if v == "OK") / denom, 4) if n else 0.0,
        "gap_rate": round(sum(1 for v in verdicts if v == "GAP") / denom, 4) if n else 0.0,
        "wrong_rate": round(sum(1 for v in verdicts if v == "WRONG") / denom, 4) if n else 0.0,
    }
    for key in ("keypoint_cov", "num_match", "source_hit", "ctx_recall", "ctx_precision", "cite_ok"):
        vals = agg.get(key) or []
        summary[key] = round(sum(vals) / len(vals), 4) if vals else 0.0
    summary["keypoint_n"] = len(agg.get("keypoint_cov") or [])
    # 数值幻觉：按“数字 token 加权”汇总（含幻觉数字数 / 总数字数），另记题级计数
    num_total = num_bad = h_cases = h_n = 0
    for m in metrics_list:
        nt = m.get("num_total")
        if nt is None:
            continue
        h_n += 1
        nt = int(nt or 0)
        nb = int(m.get("num_halluc") or 0)
        num_total += nt
        num_bad += nb
        if nb > 0:
            h_cases += 1
    summary["halluc_rate"] = round(num_bad / num_total, 4) if num_total else 0.0
    summary["halluc_nums_total"] = num_bad
    summary["halluc_cases"] = h_cases
    summary["halluc_n"] = h_n
    summary["citation_consistency"] = summary.pop("cite_ok")
    summary["citation_n"] = len(agg.get("cite_ok") or [])
    summary["ctx_n"] = len(agg.get("ctx_precision") or [])
    summary["cite_invalid_total"] = sum(int(m.get("cite_invalid") or 0) for m in metrics_list)
    ttfts = []
    for m in metrics_list:
        try:
            if m.get("ttft_ms") is not None and float(m["ttft_ms"]) > 0:
                ttfts.append(float(m["ttft_ms"]))
        except (TypeError, ValueError):
            continue
    summary["ttft_p50"] = _percentile(ttfts, 0.50)
    summary["ttft_p95"] = _percentile(ttfts, 0.95)
    summary["ttft_n"] = len(ttfts)
    summary["count"] = total
    return summary


def evaluate(pipeline, testset, retriever_top_k=None, progress=None, max_tokens=None):
    """对单个流水线做评估，返回逐题结果与汇总指标。

    max_tokens: 限制生成长度以提速（评估答案通常很短；None 用默认）。
    """
    rows = []
    for i, item in enumerate(testset):
        if progress:
            progress(i, len(testset), item.get("question", ""))
        q = item["question"]
        t0 = time.time()
        res = pipeline.answer(q, top_k=retriever_top_k, max_tokens=max_tokens)
        elapsed = time.time() - t0
        pred = res.get("answer", "")
        sources = res.get("sources", []) or []
        ttft = (res.get("latency") or {}).get("first_token_ms")
        m = score_case(item, pred, sources, contexts=res.get("contexts"),
                       ttft_ms=ttft, answer_path=res.get("answer_path"))
        rows.append({
            "id": i, "question": q, "gold": item.get("gold", ""), "pred": pred,
            "verdict": m["verdict"],
            "keypoint_cov": m["keypoint_cov"],
            "num_match": m["num_match"], "source_hit": m["source_hit"],
            "source_basis": m["source_basis"], "cited": m["cited"],
            "refused": m["refused"], "top_score": m["top_score"],
            "ctx_recall": m["ctx_recall"], "ctx_precision": m["ctx_precision"],
            "ctx_chunks": m["ctx_chunks"], "ctx_rel": m["ctx_rel"],
            "cite_ok": m["cite_ok"], "cite_total": m["cite_total"],
            "cite_invalid": m["cite_invalid"],
            "num_total": m["num_total"], "num_halluc": m["num_halluc"],
            "halluc_rate": m["halluc_rate"], "halluc_nums": m["halluc_nums"],
            "ttft_ms": m["ttft_ms"],
            "elapsed": round(elapsed, 2), "sources": sources,
        })
    summary = summarize([r for r in rows], total=len(rows))
    return {"summary": summary, "rows": rows}


def config_K(top_k=None):
    import config
    return top_k or config.RETRIEVE_TOP_K


def export_excel(result, path, comparison=None, meta=None):
    """把评估结果导出为 Excel（汇总 / 逐题结果 / 说明）。

    result: {"summary": {...}, "rows": [...]}，即 evaluate() 或 Web 评估的返回值。
    comparison: 已废弃（保留参数兼容旧调用方，不再导出对照实验页）。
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
        ("测试集", meta.get("测试集", "tests/testset.json（50 题）")),
        ("样本数", meta.get("样本数", summary.get("count", len(rows)))),
        ("索引", meta.get("索引", meta.get("index", "—"))),
        ("模型", meta.get("模型", "—")),
    ]
    r = 3
    for k, v in meta_rows:
        ws.cell(row=r, column=1, value=k).font = Font(name="微软雅黑", size=10, bold=True)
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
        "ok_rate": ("OK 率（回答正确）", "判定为 OK 的题目占比：命中期望要点/数值且无禁止性错误"),
        "gap_rate": ("GAP 率（资料缺口）", "判定为 GAP 的题目占比：题目对应的资料确实缺失、系统如实说明"),
        "wrong_rate": ("WRONG 率（错误）", "判定为 WRONG 的题目占比：该答未答对、拒答本可回答的问题或答非所问"),
        "keypoint_cov": ("要点完整率", "参考答案要点（keywords）在生成答案中的覆盖比例（连续分；资料缺口题不计）"),
        "num_match": ("数字匹配", "数值题关键数字与参考答案一致的比例；仅统计含数字答案的题"),
        "source_hit": ("来源命中率", "按答案 [n] 引用对应的来源判定是否命中期望来源（无引用时按全部来源）"),
        "halluc_rate": ("数值幻觉率", "答案中既不在上下文/问题、也不在参考答案里的数字占比（数字级加权；仅统计走检索生成且含数字的题）"),
        "halluc_cases": ("含幻觉数字题数", "存在至少 1 个无依据数字的题目数"),
        "halluc_nums_total": ("幻觉数字总数", "全部题目中无依据数字的个数合计"),
        "ctx_recall": ("Context Recall（上下文召回）", "期望要点词在实际送入生成的上下文中的覆盖比例（提示词/上下文收缩零退化护栏）"),
        "ctx_precision": ("Context Precision（上下文精确）", "送入生成的上下文中相关块占比（来源命中或含要点词），量化上下文噪声"),
        "citation_consistency": ("引用编号一致性", "答案 [n] 全部指向来源表有效编号，且上下文块 cite_id 与来源编号一一对应；按适用题目均值计"),
        "cite_invalid_total": ("越界引用总数", "全部题目中 [n] 超出/不存在于来源表的引用次数"),
        "ttft_p50": ("TTFT P50 (ms)", "首 token 时延中位数（仅生成类回答，不含结构化/缺口直答）"),
        "ttft_p95": ("TTFT P95 (ms)", "首 token 时延 P95（最近秩法），衡量质量不退化前提下的速度改善"),
        "count": ("样本数", "参与评估的题目数"),
        "keypoint_n": ("要点指标样本数", "参与要点完整率统计的题目数（不含资料缺口题）"),
        "halluc_n": ("数值幻觉样本数", "参与数值幻觉统计的题目数（走检索生成且答案含数字）"),
        "ctx_n": ("上下文指标样本数", "实际送入生成上下文的题目数"),
        "citation_n": ("引用指标样本数", "出现引用编号或送入上下文的题目数"),
        "ttft_n": ("TTFT 样本数", "记录到首 token 时延（生成类）的题目数"),
    }
    order = ["ok_rate", "gap_rate", "wrong_rate", "keypoint_cov", "num_match", "source_hit",
             "halluc_rate", "halluc_cases", "halluc_nums_total",
             "ctx_recall", "ctx_precision", "citation_consistency", "cite_invalid_total",
             "ttft_p50", "ttft_p95",
             "count", "keypoint_n", "halluc_n", "ctx_n", "citation_n", "ttft_n"]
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
        if k in used or k == "elapsed_s" or k in ("kw_cov", "source_utilization", "source_util_n"):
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
    headers = ["序号", "问题", "参考答案", "生成答案", "判定", "要点完整率",
               "数字匹配", "来源命中", "上下文召回", "上下文精确", "引用一致",
               "TTFT(ms)", "引用编号", "幻觉数字", "拒答", "Top1分数",
               "耗时(s)", "来源数", "来源"]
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

    def yn(v):
        if v is None:
            return "—"
        return "是" if v else "否"

    for i, row in enumerate(rows, 2):
        srcs = row.get("sources") or []
        src_text = "\n".join(
            f"[{s.get('id', j + 1)}] {s.get('title', '')}\n{s.get('url', '')}"
            for j, s in enumerate(srcs)
        )
        cited = row.get("cited")
        cited_text = ",".join(f"[{c}]" for c in cited) if cited else "—"
        halluc = row.get("halluc_nums")
        halluc_text = ",".join(halluc) if halluc else "—"
        vals = [
            row.get("id", i - 1), row.get("question", ""), row.get("gold", ""),
            row.get("pred", ""), row.get("verdict") or "—",
            fmt(row.get("keypoint_cov")),
            fmt(row.get("num_match")), hit_text(row.get("source_hit")),
            fmt(row.get("ctx_recall")), fmt(row.get("ctx_precision")),
            yn(row.get("cite_ok")), fmt(row.get("ttft_ms")),
            cited_text, halluc_text, fmt(row.get("refused")), fmt(row.get("top_score")),
            fmt(row.get("elapsed")), len(srcs), src_text,
        ]
        for c, v in enumerate(vals, 1):
            ws2.cell(row=i, column=c, value=v)
    style_body(ws2, 2, max(2, len(rows) + 1), len(headers), wrap_cols=(2, 3, 4, 19))
    set_widths(ws2, [6, 30, 24, 46, 9, 10, 9, 9, 10, 10, 9, 10, 11, 12, 7, 10, 9, 8, 52])
    ws2.freeze_panes = "A2"
    if rows:
        ws2.auto_filter.ref = f"A1:S{len(rows) + 1}"
    for r in range(2, len(rows) + 2):
        ws2.row_dimensions[r].height = 46

    # ---------- 3. 说明 ----------
    ws4 = wb.create_sheet("说明")
    ws4.sheet_view.showGridLines = False
    ws4.merge_cells("A1:D1")
    ws4["A1"] = "指标口径与使用说明"
    ws4["A1"].font = title_font
    ws4["A1"].alignment = center
    notes = [
        "1. 本工作簿由测试评估模块导出，用于最终报告表格引用；数据随评估运行时间变化。",
        "2. 判定采用三分口径：OK（命中期望要点/数值且无禁用错误）、GAP（资料缺口题如实说明未收录）、WRONG（该答未答对、拒答本可回答的问题或答非所问）。",
        "3. 主指标为 OK 率；数字匹配、来源命中为回答层辅助指标。不再使用分词 F1（短语参考答案与长句答案不可比）与无检索对照 F1。",
        "4. 来源命中率优先按答案中 [n] 引用的来源判定（与上下文编号体系一致），答案未引用时回退比较全部返回来源；未标注期望来源的题记“—”。",
        "5. 数字匹配仅统计含明确数字参考答案的题目；无数值题记为“—”。",
        "6. Context Recall 为期望要点词送入最终上下文的覆盖比例；Context Precision 为上下文块中相关块（期望来源或含要点词）的占比；仅统计经过检索并组装上下文送生成的题目（样本数见“上下文指标样本数”）。",
        "7. 引用编号一致性校验答案 [n] 是否全部指向来源表有效编号、上下文块 cite_id 是否与 build_context 来源编号一致（同一 URL 多块共用同一编号）。",
        "8. TTFT 为首 token 时延（仅生成类回答记录，结构化/缺口直答不进入样本），汇总 P50 与 P95，用于验证质量不退化前提下的速度改善。",
        "9. 要点完整率：参考答案要点词（keywords）在答案中的覆盖比例（连续分，观察答对但漏要点）；资料缺口题不计入。",
        "10. 数值幻觉率：答案中既不在上下文（文本+标题）、也不在问题与参考答案里的数字占比（按数字 token 加权）；参考答案中的数字视为可核对的正确派生值，不计幻觉；仅统计走检索生成且含数字的题目。",
        "11. 本项目正式测试集为 tests/testset.json 的 50 题；命令行完整套件 scripts/eval_suite.py 另含回归/政策/路由/多轮用例（--group testset 即同一套 50 题）。",
        "12. 未做统计显著性检验，样本量有限，结论只具有趋势意义。",
    ]
    for i, line in enumerate(notes, 3):
        ws4.merge_cells(start_row=i, start_column=1, end_row=i, end_column=4)
        cell = ws4.cell(row=i, column=1, value=line)
        cell.font = note_font
        cell.alignment = left
        ws4.row_dimensions[i].height = 30
    set_widths(ws4, [18, 18, 18, 18])

    wb.save(path)
    return path


if __name__ == "__main__":
    print("评估模块：请通过 scripts/run_eval.py 或 Web 评估页运行")
