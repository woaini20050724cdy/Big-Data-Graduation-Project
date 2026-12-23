# -*- coding: utf-8 -*-
"""回答质量回归：四类问题（复杂计算 / 口语模糊 / 逻辑推理 / 最新资讯）。

判定口径：
- OK      命中期望答案，且未拒答
- FAIL    拒答（资料其实覆盖该问题）
- CHECK   答了但不含期望要点，或属于“资料未收录”的合理拒答 → 需人工看原文
- 同时打印答案正文，便于核对是否编造

用法::

    python scripts/quality_suite.py            # 全部用例
    python scripts/quality_suite.py calc       # 只跑某一类（calc/loose/logic/news）
"""
from __future__ import annotations

import asyncio
import os
import sys
import time

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

from app.api.deps import get_rag_service  # noqa: E402

_REFUSE_PREFIX = ("资料中未收录", "暂无法回答", "该问题超出", "知识库尚未就绪")

# type: calc=复杂计算 loose=口语模糊 logic=逻辑推理 news=最新资讯
# expect: 可接受的答案片段（任一组合命中即通过）；allow_refuse: 资料确无数据时允许如实说明
CASES = [
    # ---------------- 复杂计算题 ----------------
    {"id": "calc-1", "type": "calc",
     "q": "按2026年章程，工科类优势学科专业的学费上浮后，加住宿费，假设标准四年不变，预收额合计多少",
     "expect": [["31520"]]},
    {"id": "calc-2", "type": "calc",
     "q": "文科类专业四年学费加住宿费合计多少钱",
     "expect": [["26800"]]},
    {"id": "calc-3", "type": "calc",
     "q": "艺术类专业两年的学费和住宿费预收合计多少",
     "expect": [["16600"]]},
    {"id": "calc-4", "type": "calc",
     "q": "工科类优势学科专业每年比普通工科专业多交多少学费",
     "expect": [["580"]]},

    # ---------------- 口语化 / 模糊表达 ----------------
    {"id": "loose-1", "type": "loose", "q": "南邮在哪啊",
     "expect": [["仙林"], ["文苑路"], ["南京"]]},
    {"id": "loose-2", "type": "loose", "q": "一年学费多少钱啊",
     "expect": [["5200"], ["5500"], ["5800"]]},
    {"id": "loose-3", "type": "loose", "q": "学校有几个校区",
     "expect": [["共 3 个"], ["三个"], ["3 个"]]},
    {"id": "loose-4", "type": "loose", "q": "宿舍费贵不贵",
     "expect": [["1500"], ["住宿费"]]},
    {"id": "loose-5", "type": "loose", "q": "想考南邮咋报名啊",
     "expect": [["招生"], ["报名"]]},

    # ---------------- 简单逻辑推理 ----------------
    {"id": "logic-1", "type": "logic",
     "q": "工科类优势学科读四年，比普通工科总共多交多少学费",
     "expect": [["2320"]]},
    {"id": "logic-2", "type": "logic", "q": "南邮是公办还是民办",
     "expect": [["公办"]]},
    {"id": "logic-3", "type": "logic", "q": "三牌楼校区在哪儿",
     "expect": [["新模范马路"], ["模范马路"]]},
    {"id": "logic-4", "type": "logic", "q": "学校的校训是什么",
     "expect": [["厚德"]]},
    {"id": "logic-5", "type": "logic",
     "q": "文科生四年的总费用大概是艺术生的百分之多少",
     "expect": [["80"], ["81"]]},

    # ---------------- 最新校园资讯 ----------------
    {"id": "news-1", "type": "news", "q": "2026年招生章程是什么时候发布的",
     "expect": [["2026"]]},
    {"id": "news-2", "type": "news", "q": "最近学校有什么新闻动态",
     "expect": [["2026"]]},
    {"id": "news-3", "type": "news", "q": "2026年江苏省物理类录取最低分是多少",
     "expect": [["未找到"], ["未收录"], ["未提及"]], "allow_refuse": True},
    {"id": "news-4", "type": "news", "q": "南邮现在的校长是谁",
     "expect": [["校长"]], "allow_refuse": True},
]


def _refused(text: str, done: dict) -> bool:
    return bool(done.get("insufficient")) or text.strip().startswith(_REFUSE_PREFIX)


def _hit(text: str, expect) -> bool:
    return any(all(k in text for k in group) for group in (expect or []))


async def run(case: dict) -> dict:
    rag = get_rag_service()
    text, sources, done = "", [], {}
    t0 = time.perf_counter()
    try:
        async for ev in rag.stream_events(case["q"]):
            if ev["event"] == "delta":
                text += ev.get("text") or ""
            elif ev["event"] == "sources":
                sources = ev.get("sources") or []
            elif ev["event"] == "done":
                done = ev
    except Exception as exc:  # noqa: BLE001
        return {**case, "text": "EXC: %s" % exc, "verdict": "FAIL", "ms": 0}
    ms = round((time.perf_counter() - t0) * 1000)
    refused = _refused(text, done)
    if refused:
        verdict = "CHECK" if case.get("allow_refuse") else "FAIL"
    elif _hit(text, case.get("expect")):
        verdict = "OK"
    else:
        verdict = "CHECK"
    return {**case, "text": text, "sources": sources, "refused": refused,
            "verdict": verdict, "ms": ms, "intent": done.get("intent"),
            "latency": done.get("latency", {})}


async def main(want: str | None) -> int:
    cases = [c for c in CASES if not want or c["type"] == want]
    results = []
    for c in cases:
        r = await run(c)
        results.append(r)
        print("\n[%s] %s  （%s ms，intent=%s，来源 %d 条）"
              % (r["id"], r["q"], r["ms"], r.get("intent"), len(r.get("sources") or [])))
        print("  → %s | %s" % (r["verdict"], (r["text"] or "").replace("\n", " ")[:260]))
        if r.get("latency"):
            print("    检索 %sms · 首字 %sms · 生成 %sms"
                  % (r["latency"].get("retrieval_ms"), r["latency"].get("first_token_ms"),
                     r["latency"].get("decode_ms")))

    print("\n===== 汇总 =====")
    for t, label in (("calc", "复杂计算"), ("loose", "口语模糊"),
                     ("logic", "逻辑推理"), ("news", "最新资讯")):
        rows = [r for r in results if r["type"] == t]
        if not rows:
            continue
        ok = sum(1 for r in rows if r["verdict"] == "OK")
        print("%s：OK %d/%d，CHECK %d，FAIL %d"
              % (label, ok, len(rows),
                 sum(1 for r in rows if r["verdict"] == "CHECK"),
                 sum(1 for r in rows if r["verdict"] == "FAIL")))
    fails = [r["id"] for r in results if r["verdict"] == "FAIL"]
    print("需修：%s" % (", ".join(fails) if fails else "无"))
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None)))
