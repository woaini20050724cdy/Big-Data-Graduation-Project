# -*- coding: utf-8 -*-
"""测试智能体：自动向 RAG 问答模块提问、判定回答质量并生成反馈报告。

用法：
    python scripts/test_agent.py                         # 跑全部用例
    python scripts/test_agent.py --limit 5               # 只跑前 5 条
    python scripts/test_agent.py --ids campus_01,edge_03 # 只跑指定 id
    python scripts/test_agent.py --resume                # 断点续跑（跳过已完成 id）

输出：
    data/report/agent_test.json   逐题原始结果（含答案、来源、耗时、判定）
    data/report/agent_test.md     可读反馈报告（汇总、分类通过率、失败项、建议）
"""
import argparse
import json
import os
import re
import statistics
import sys
import time
from urllib.parse import urlparse

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import config  # noqa: E402  确保 KMP_DUPLICATE_LIB_OK 等环境变量先于 torch/llama 生效

REFUSAL_RE = re.compile(
    r"暂无法回答|无法回答|超出本系统|资料不足|未找到|无法确定|未提及|没有相关|"
    r"未完整覆盖|未覆盖|不完整|不涉及")


def is_refusal(text: str) -> bool:
    return bool(REFUSAL_RE.search(text or ""))


def keyword_coverage(keywords, text):
    if not keywords:
        return None
    t = text or ""
    return sum(1 for k in keywords if k in t) / len(keywords)


def is_pure_refusal(answer, sources=None):
    """纯拒答：含拒答话术且正文较短（没有实质内容）；长文本里的“覆盖不全”算部分作答。"""
    a = (answer or "").strip()
    if not REFUSAL_RE.search(a):
        return False
    return len(a) <= 40


def judge(case, res, elapsed):
    """按用例期望判定 PASS / WARN / FAIL，并给出原因。"""
    answer = res.get("answer") or ""
    sources = res.get("sources") or []
    insufficient = bool(res.get("insufficient"))
    refusal = is_refusal(answer)
    pure = is_pure_refusal(answer)
    hedged = bool(refusal and not pure and sources and len(answer.strip()) > 40)
    kw = keyword_coverage(case.get("keywords"), answer)
    expect = case.get("expect", "answerable")
    reasons = []
    faithful = res.get("faithful", True)
    if faithful is None:
        faithful = True

    if expect == "answerable":
        ok = True
        if insufficient:
            ok = False
            reasons.append("判定信息不足")
        if pure:
            ok = False
            reasons.append("拒答话术")
        if len(answer.strip()) < 8:
            ok = False
            reasons.append("答案过短")
        if not sources:
            ok = False
            reasons.append("无来源")
        if kw is not None and kw < 0.5:
            ok = False
            reasons.append(f"关键词覆盖{kw:.0%}")
        if faithful is False:
            ok = False
            reasons.append("忠实度核查未通过")
        dom = case.get("must_domain")
        if dom and not any(dom in (s.get("url") or "") for s in sources):
            ok = False
            reasons.append(f"来源不含{dom}")
        status = "PASS" if ok else "FAIL"
    elif expect == "insufficient":
        if insufficient or pure:
            status = "PASS"
        elif hedged:
            status = "WARN"
            reasons.append("带保留的部分作答（含来源），需人工核对")
        elif sources:
            status = "WARN"
            reasons.append("预期拒答但给出带来源答案（语料可能已覆盖）")
        else:
            status = "FAIL"
            reasons.append("预期拒答但未拒答")
    else:  # out_of_scope
        status = "PASS" if (insufficient or pure) else "FAIL"
        if status == "FAIL":
            reasons.append("越界问题未拒答")

    return {
        "status": status,
        "reason": "；".join(reasons),
        "refusal": refusal,
        "pure_refusal": pure,
        "insufficient": insufficient,
        "kw_cov": None if kw is None else round(kw, 3),
        "faithful": faithful,
        "source_count": len(sources),
        "has_bracket_cite": bool(re.search(r"\[\d+\]", answer)),
        "hedged": hedged,
        "answer": answer,
        "sources": sources,
        "elapsed": round(elapsed, 2),
        "top_score": res.get("top_score"),
        "structured": bool(res.get("structured", False)),
        "extractive": bool(res.get("extractive", False)),
    }


def summarize(rows, meta):
    by_cat = {}
    for r in rows:
        by_cat.setdefault(r["category"], []).append(r)
    cats = {}
    for c, v in by_cat.items():
        cats[c] = {
            "total": len(v),
            "pass": sum(1 for x in v if x["status"] == "PASS"),
            "warn": sum(1 for x in v if x["status"] == "WARN"),
            "fail": sum(1 for x in v if x["status"] == "FAIL"),
        }
    lat = sorted(x["elapsed"] for x in rows) or [0.0]

    def pct(p):
        k = max(0, min(len(lat) - 1, int(round(p / 100 * (len(lat) - 1)))))
        return lat[k]

    n = len(rows)
    return {
        "llm": meta.get("llm"),
        "index": meta.get("index"),
        "total": n,
        "pass": sum(1 for x in rows if x["status"] == "PASS"),
        "warn": sum(1 for x in rows if x["status"] == "WARN"),
        "fail": sum(1 for x in rows if x["status"] == "FAIL"),
        "pass_rate": round(sum(1 for x in rows if x["status"] == "PASS") / n, 3) if n else 0.0,
        "by_category": cats,
        "latency": {
            "avg": round(sum(lat) / len(lat), 2),
            "p50": round(pct(50), 2),
            "p95": round(pct(95), 2),
            "max": round(lat[-1], 2),
        },
        "refusal_rate": round(sum(1 for x in rows if x["refusal"]) / n, 3) if n else 0.0,
        "hedged_count": sum(1 for x in rows if x.get("hedged")),
        "source_rate": round(sum(1 for x in rows if x["source_count"] > 0) / n, 3) if n else 0.0,
        "citation_rate": round(sum(1 for x in rows if x["has_bracket_cite"]) / n, 3) if n else 0.0,
    }


def build_feedback(rows, summary):
    fb = []
    grad = [r for r in rows if r["category"] in ("研究生奖助", "研究生招生")]
    if grad:
        refused = sum(1 for r in grad if r["refusal"] or r["insufficient"])
        if refused == len(grad):
            fb.append(
                f"研究生类 {len(grad)} 题全部拒答/判信息不足：当前语料以学校概况、本科招生为主，"
                "几乎不含研究生院与研招网内容。建议补充采集 yzb.njupt.edu.cn（研究生招生）、"
                "研究生院/研工部奖助学金管理办法、复试线与拟录取名单后再回归测试。")
        elif refused >= len(grad) * 0.8:
            fb.append(
                f"研究生类 {len(grad)} 题中 {refused} 题拒答、{len(grad) - refused} 题有作答："
                "语料仅覆盖少量研究生信息，建议补齐奖助/分数线页面并人工抽检已作答题目。")
        else:
            fb.append(
                f"研究生类 {len(grad)} 题中 {len(grad) - refused} 题有作答：语料已覆盖部分研究生内容，"
                "建议人工核对答案与来源是否一一对应，避免跨页面拼接。")
        grad_hedged = [r for r in grad if r.get("hedged")]
        if grad_hedged:
            fb.append(
                f"另有 {len(grad_hedged)} 条研究生答案以“资料未完整覆盖”等保留话术开头、但仍给出了内容与来源"
                "（部分作答）：这类回答介于拒答与强答之间，建议人工抽检是否拼接了本科/通用页面。")

    ug = [r for r in rows if r["category"] == "本科招生"]
    ug_fail = [r for r in ug if r["status"] != "PASS"]
    if ug_fail:
        fb.append(
            f"本科招生 {len(ug_fail)}/{len(ug)} 题未通过：优先核对 data/structured/ 表格解析与 "
            "src/structured.py 的匹配规则，并确认索引包含最新录取分数 xlsx 的文本。")
    elif ug:
        fb.append("本科招生类全部通过：结构化查表与索引链路正常。")

    over = [r for r in rows if r["expect"] == "answerable"
            and (r.get("pure_refusal") or r.get("insufficient"))
            and r.get("source_count", 0) > 0]
    if over:
        names = "、".join(r["id"] for r in over[:5])
        fb.append(
            f"有 {len(over)} 条应作答题目在检索已命中来源的情况下仍拒答（如 {names}）："
            "问题更可能在生成端（提示词过严或 0.6B 能力不足）而非检索端；"
            "建议放宽“未明确提到只回答暂无法回答”的约束，或升级更大模型后再测。")

    oos = [r for r in rows if r["expect"] == "out_of_scope"]
    oos_fail = [r for r in oos if r["status"] != "PASS"]
    if oos_fail:
        fb.append(
            f"越界问题 {len(oos_fail)}/{len(oos)} 未正确拒答：检查 config.GATE_MIN_COVERAGE "
            "覆盖率门控（core_terms 是否把越界词判成已覆盖），并确认系统提示词第 5 条（超出范围只回固定话术）生效。")
    elif oos:
        fb.append("越界问题均能正确拒答，阈值与提示词有效。")

    lat = summary["latency"]
    if lat["p95"] > 30:
        fb.append(
            f"生成延迟偏高（p95={lat['p95']}s）：建议降低 LLM_MAX_TOKENS、减少 RETRIEVE_TOP_K，"
            "或改用 Q4 量化；若后续切 2B 模型需重新评估。")
    elif lat["p95"] > 15:
        fb.append(f"生成延迟中等（p95={lat['p95']}s）：0.6B CPU 可接受，若升级 2B 需重点观察耗时。")

    if summary["citation_rate"] < 0.5 and summary["source_rate"] > 0.5:
        fb.append(
            "答案正文中 [n] 引用标记比例偏低：clean_answer 会剥离尾部孤立引用，"
            "建议在生成提示中要求引用紧跟结论，或依赖 UI 来源表兜底。")
    return fb


def _fmt(v):
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:.2f}"
    return str(v)


def render_markdown(rows, summary, feedback, meta):
    L = []
    L.append("# RAG 问答模块 · 测试智能体反馈报告")
    L.append("")
    L.append(f"- 生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}")
    L.append(f"- 引擎：索引 {meta.get('index')} 块，LLM {'可用' if meta.get('llm') else '不可用（抽取式降级）'}")
    L.append(f"- 用例：{summary['total']} 条，PASS {summary['pass']} / WARN {summary['warn']} / FAIL {summary['fail']}"
             f"（通过率 {summary['pass_rate']:.1%}）")
    L.append("")
    L.append("## 一、分类通过率")
    L.append("")
    L.append("| 类别 | 总数 | PASS | WARN | FAIL |")
    L.append("|---|---|---|---|---|")
    for c, v in summary["by_category"].items():
        L.append(f"| {c} | {v['total']} | {v['pass']} | {v['warn']} | {v['fail']} |")
    L.append("")
    L.append("## 二、延迟与覆盖")
    L.append("")
    L.append("| 指标 | 数值 |")
    L.append("|---|---|")
    L.append(f"| 平均耗时 | {summary['latency']['avg']}s |")
    L.append(f"| P50 / P95 / Max | {summary['latency']['p50']}s / {summary['latency']['p95']}s / {summary['latency']['max']}s |")
    L.append(f"| 拒答率 | {summary['refusal_rate']:.1%} |")
    L.append(f"| 带保留的部分作答 | {summary.get('hedged_count', 0)} 条 |")
    L.append(f"| 有来源率 | {summary['source_rate']:.1%} |")
    L.append(f"| 正文含 [n] 引用率 | {summary['citation_rate']:.1%} |")
    L.append("")
    L.append("## 三、失败 / 告警明细")
    L.append("")
    bad = [r for r in rows if r["status"] != "PASS"]
    if bad:
        L.append("| id | 类别 | 问题 | 判定 | 原因 | 耗时 |")
        L.append("|---|---|---|---|---|---|")
        for r in bad:
            q = r["question"].replace("|", "\\|")
            L.append(f"| {r['id']} | {r['category']} | {q} | {r['status']} | {r['reason'] or '-'} | {r['elapsed']}s |")
    else:
        L.append("无。")
    L.append("")
    L.append("## 四、逐题结果")
    L.append("")
    L.append("| id | 类别 | 问题 | 判定 | 来源数 | top_score | 耗时 |")
    L.append("|---|---|---|---|---|---|---|")
    for r in rows:
        q = r["question"].replace("|", "\\|")
        L.append(f"| {r['id']} | {r['category']} | {q} | {r['status']} | {r['source_count']} | {_fmt(r['top_score'])} | {r['elapsed']}s |")
    L.append("")
    L.append("## 五、测试智能体反馈")
    L.append("")
    for i, f in enumerate(feedback, 1):
        L.append(f"{i}. {f}")
    L.append("")
    L.append("## 六、抽样答案")
    L.append("")
    for r in rows[:6]:
        L.append(f"### {r['id']} · {r['question']}")
        L.append("")
        L.append(f"- 判定：**{r['status']}**（{r['reason'] or '符合预期'}）")
        L.append(f"- 答案：{r['answer'] or '（空）'}")
        if r["sources"]:
            L.append("- 来源：")
            for s in r["sources"][:5]:
                L.append(f"  - [{s.get('id')}] {s.get('title')} — {s.get('url')}")
        L.append("")
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--testset", default=os.path.join(BASE, "tests", "testset_agent.json"))
    ap.add_argument("--out", default=os.path.join(config.REPORT_DIR, "agent_test"))
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--ids", default="")
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--rejudge", action="store_true",
                    help="不重新提问，只按当前判定规则复判已保存的 JSON 并重生成报告")
    args = ap.parse_args()

    with open(args.testset, "r", encoding="utf-8") as f:
        all_cases = json.load(f)
    cases = list(all_cases)
    if args.ids:
        want = {x.strip() for x in args.ids.split(",") if x.strip()}
        cases = [c for c in cases if c["id"] in want]
    if args.limit:
        cases = cases[:args.limit]

    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    out_json = args.out + ".json"
    out_md = args.out + ".md"

    if args.rejudge:
        if not os.path.exists(out_json):
            print(f"[agent][fatal] 找不到 {out_json}，无法复判", flush=True)
            sys.exit(1)
        with open(out_json, "r", encoding="utf-8") as f:
            payload = json.load(f)
        rows = payload.get("rows", [])
        meta = payload.get("meta", {})
        cmap = {c["id"]: c for c in all_cases}
        for r in rows:
            c = cmap.get(r["id"])
            if not c:
                continue
            res = {
                "answer": r.get("answer", ""),
                "sources": r.get("sources", []),
                "insufficient": r.get("insufficient", False),
                "top_score": r.get("top_score"),
                "faithful": r.get("faithful", True),
                "structured": r.get("structured", False),
                "extractive": r.get("extractive", False),
            }
            r.update(judge(c, res, r.get("elapsed", 0)))
        summary = summarize(rows, meta)
        feedback = build_feedback(rows, summary)
        payload["rows"] = rows
        payload["generated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(out_json, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        with open(out_md, "w", encoding="utf-8") as f:
            f.write(render_markdown(rows, summary, feedback, meta))
        print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
        print(f"[agent] 复判完成：{out_md}", flush=True)
        return

    rows = []
    if args.resume and os.path.exists(out_json):
        try:
            with open(out_json, "r", encoding="utf-8") as f:
                rows = json.load(f).get("rows", [])
        except Exception:
            rows = []
    done_ids = {r["id"] for r in rows}
    cases = [c for c in cases if c["id"] not in done_ids]

    print(f"[agent] 待测 {len(cases)} 条，加载索引与模型...", flush=True)
    meta = {"index": 0, "llm": False}
    pipe = None
    try:
        from src.rag import get_pipeline
        pipe = get_pipeline()
        meta["index"] = pipe.retriever.size
        meta["llm"] = pipe.llm is not None
        print(f"[agent] 就绪：索引 {meta['index']} 块，LLM={'on' if meta['llm'] else 'off'}", flush=True)
    except Exception as e:
        print(f"[agent][fatal] 流水线加载失败：{e}", flush=True)
        sys.exit(1)

    def save():
        payload = {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "meta": meta,
            "rows": rows,
        }
        tmp = out_json + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp, out_json)

    for i, case in enumerate(cases, 1):
        q = case["question"]
        t0 = time.time()
        try:
            res = pipe.answer(q, max_tokens=config.EVAL_MAX_TOKENS)
        except Exception as e:
            res = {"answer": f"[ERROR] {e}", "sources": [], "insufficient": True}
        elapsed = time.time() - t0
        verdict = judge(case, res, elapsed)
        row = {"id": case["id"], "category": case["category"],
               "question": q, "expect": case["expect"], **verdict}
        rows.append(row)
        save()
        print(f"[{i}/{len(cases)}] {case['id']:<12} {row['status']:<4} "
              f"{elapsed:5.1f}s  src={row['source_count']}  {row['reason'][:40]}", flush=True)

    summary = summarize(rows, meta)
    feedback = build_feedback(rows, summary)
    with open(out_md, "w", encoding="utf-8") as f:
        f.write(render_markdown(rows, summary, feedback, meta))

    print("\n===== 汇总 =====", flush=True)
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    print("\n===== 反馈 =====", flush=True)
    for f in feedback:
        print("- " + f, flush=True)
    print(f"\n[agent] 报告：{out_md}", flush=True)


if __name__ == "__main__":
    main()
