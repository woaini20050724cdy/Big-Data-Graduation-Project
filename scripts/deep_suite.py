# -*- coding: utf-8 -*-
"""复杂问题（多步计算 / 跨表推理）效果记录：20 条，结果用于 docs/复杂问题测试记录.md。

分组：
- plan    综合评价选科计划合计（依赖 zhcp_2026.json）
- fee     学费/住宿费多步计算（依赖 fees_2026.json）
- teacher 教师折算/生师比反推（依赖 teacher_ratio.json）
- area    实验教学中心面积占比（依赖 lab_centers.json）
- table   录取分数表查询（依赖 data/raw/files 下的 xlsx）
- school  学校概况事实（学校简介页）
- mixed   跨类别混合推理

判定：
- OK       给出具体结论且含期望要点
- GAP      资料缺数据，如实说明未收录/未找到（非编造）
- WRONG    拒答或答非所问（贴无关原文 / 口径错）

用法::

    python scripts/deep_suite.py            # 全部 20 条
    python scripts/deep_suite.py fee        # 只跑某一组
"""
from __future__ import annotations

import asyncio
import os
import sys
import time

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

from app.api.deps import get_rag_service  # noqa: E402

_REFUSE_PREFIX = ("资料中未收录", "资料中未找到", "暂无法回答", "该问题超出", "知识库尚未就绪")

CASES = [
    # ---------------- 综合评价选科计划 ----------------
    {"id": "plan-1", "group": "plan",
     "q": "2026年综合评价中，首选物理、再选政治和地理的考生，仅按选科条件筛选，可报专业的计划合计多少人？",
     "expect": [["人"]], "gap_ok": True},
    {"id": "plan-2", "group": "plan",
     "q": "2026年综合评价中，首选历史、再选不限的考生，可报专业的计划合计多少人？",
     "expect": [["人"]], "gap_ok": True},
    {"id": "plan-3", "group": "plan",
     "q": "2026年综合评价中，首选物理、再选化学的考生，可报专业的计划合计多少人？",
     "expect": [["人"]], "gap_ok": True},

    # ---------------- 学费 / 住宿费多步计算 ----------------
    {"id": "fee-1", "group": "fee",
     "q": "按2026年章程，工科类优势学科专业的学费上浮后，加住宿费，假设标准四年不变，预收额合计多少？",
     "expect": [["31520"]]},
    {"id": "fee-2", "group": "fee",
     "q": "按2026年章程，理科专业读四年，学费加住宿费合计多少？",
     "expect": [["28000"]]},
    {"id": "fee-3", "group": "fee",
     "q": "艺术类专业每年的学费比文科类专业多多少？",
     "expect": [["1600"]]},
    {"id": "fee-4", "group": "fee",
     "q": "按2026年章程，住宿费按四年预收，合计多少？",
     "expect": [["6000"]]},
    {"id": "fee-5", "group": "fee",
     "q": "文科生四年的总费用大概是艺术生的百分之多少？",
     "expect": [["80"]]},

    # ---------------- 教师折算 / 生师比 ----------------
    {"id": "tch-1", "group": "teacher",
     "q": "根据2023—2024学年报告的专任、外聘及折合教师人数，反推外聘折算系数，再复算生师比。",
     "expect": [["折算", "生师比"]], "gap_ok": True},
    {"id": "tch-2", "group": "teacher",
     "q": "2023—2024学年本科教学质量报告的折合教师总数是多少，生师比是多少？",
     "expect": [["折合教师", "生师比"]], "gap_ok": True},

    # ---------------- 实验教学中心面积 ----------------
    {"id": "area-1", "group": "area",
     "q": "信息与通信、电子与光学、计算机三个实验教学中心面积之和，占报告表内总面积多少？",
     "expect": [["面积", "%"]], "gap_ok": True},
    {"id": "area-2", "group": "area",
     "q": "信息与通信实验教学中心的面积是多少平方米？",
     "expect": [["平方米"]], "gap_ok": True},

    # ---------------- 录取分数表 ----------------
    {"id": "tab-1", "group": "table",
     "q": "北京各专业录取最低分", "expect": [["613"]]},
    {"id": "tab-2", "group": "table",
     "q": "南邮北京电子信息工程专业录取最低分是多少？", "expect": [["613"]]},
    {"id": "tab-3", "group": "table",
     "q": "2026年江苏省物理类录取最低分是多少？", "expect": [["未收录"], ["未找到"]],
     "gap_ok": True},
    {"id": "tab-4", "group": "table",
     "q": "录取分数统计表覆盖多少个省份？", "expect": [["30"], ["三十"]], "gap_ok": True},

    # ---------------- 学校概况 ----------------
    {"id": "sch-1", "group": "school",
     "q": "南邮现在有几个校区，分别在什么地址？", "expect": [["三牌楼", "文苑路"], ["新模范马路", "文苑路"]]},
    {"id": "sch-2", "group": "school",
     "q": "学校专任教师有多少人，全日制在校生多少人？", "expect": [["专任教师", "在校"]]},

    # ---------------- 跨类别混合 ----------------
    {"id": "mix-1", "group": "mixed",
     "q": "按2026年章程，工科类优势学科专业读四年，比文科类总共多交多少（含住宿费）？",
     "expect": [["多"]], "gap_ok": True},
    {"id": "mix-2", "group": "mixed",
     "q": "2026年综合评价招生计划与普通批次招生计划，哪个合计人数更多？",
     "expect": [["人"]], "gap_ok": True},
]


def _verdict(text: str, done: dict, case: dict) -> str:
    t = (text or "").strip()
    refused = bool(done.get("insufficient")) or t.startswith(_REFUSE_PREFIX)
    if refused or t.startswith("暂无法回答"):
        return "GAP" if case.get("gap_ok") else "WRONG"
    hit = any(all(k in t for k in g) for g in (case.get("expect") or []))
    return "OK" if hit else "WRONG"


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
        return {**case, "text": "EXC: %s" % exc, "verdict": "WRONG", "ms": 0}
    ms = round((time.perf_counter() - t0) * 1000)
    return {**case, "text": text, "sources": sources, "ms": ms,
            "intent": done.get("intent"), "latency": done.get("latency", {}),
            "verdict": _verdict(text, done, case)}


async def main(want: str | None) -> int:
    cases = [c for c in CASES if not want or c["group"] == want]
    rows = []
    for c in cases:
        r = await run(c)
        rows.append(r)
        print("\n[%s] %s  （%s ms，intent=%s，来源 %d）"
              % (r["id"], r["q"], r["ms"], r.get("intent"), len(r.get("sources") or [])))
        print("  → %s | %s" % (r["verdict"], (r["text"] or "").replace("\n", " ")[:300]))
        if r.get("latency"):
            print("    检索 %sms · 首字 %sms · 生成 %sms"
                  % (r["latency"].get("retrieval_ms"), r["latency"].get("first_token_ms"),
                     r["latency"].get("decode_ms")))
        if r.get("sources"):
            print("    来源：%s" % "；".join((s.get("title") or "")[:24]
                                             for s in r["sources"][:3]))
    print("\n===== 汇总 =====")
    for g, label in (("plan", "综合评价计划"), ("fee", "学费/住宿费"), ("teacher", "教师/生师比"),
                     ("area", "实验中心面积"), ("table", "录取分数表"), ("school", "学校概况"),
                     ("mixed", "跨类别混合")):
        sub = [r for r in rows if r["group"] == g]
        if not sub:
            continue
        print("%s：OK %d / GAP %d / WRONG %d（共 %d）"
              % (label, sum(1 for r in sub if r["verdict"] == "OK"),
                 sum(1 for r in sub if r["verdict"] == "GAP"),
                 sum(1 for r in sub if r["verdict"] == "WRONG"), len(sub)))
    print("总计：OK %d / GAP %d / WRONG %d（共 %d）"
          % (sum(1 for r in rows if r["verdict"] == "OK"),
             sum(1 for r in rows if r["verdict"] == "GAP"),
             sum(1 for r in rows if r["verdict"] == "WRONG"), len(rows)))
    return 0


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else None
    raise SystemExit(asyncio.run(main(arg)))
