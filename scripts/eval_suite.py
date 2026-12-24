# -*- coding: utf-8 -*-
"""统一评测入口（REQ-04/30/31/32）：18 条四类回归 + 20 条复杂问题 + 20 条随机提问。

判定口径（REQ-30）：
- OK     给出具体结论且命中期望要点（能力项达标）
- GAP    数据确实缺失、如实说明“未收录/未找到”（不编造；仅 data_gap 项允许）
- WRONG  拒答本可回答的问题、或答非所问（贴无关原文 / 口径错 / 要点缺失）

报告（REQ-31）：JSON + Markdown 落 dev/reports/，含逐条答案摘录、耗时、
answer_path/source_levels/gate_passed（REQ-05 指标），并与上次报告对比。

门槛（REQ-32）：WRONG > 0 或 OK 率较上次下降 → 非 0 退出。

用法::

    python scripts/eval_suite.py                     # 全部 58 条
    python scripts/eval_suite.py --group regression  # 只跑 18 条回归
    python scripts/eval_suite.py --group deep        # 只跑 20 条复杂问题
    python scripts/eval_suite.py --group random      # 只跑 20 条随机提问
    python scripts/eval_suite.py --group fee         # 按子组（calc/loose/logic/news/plan/fee/...）
    python scripts/eval_suite.py --no-compare        # 不与上次对比（仍执行 WRONG 门槛）
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

import config  # noqa: E402
from app.api.deps import get_rag_service  # noqa: E402
from scripts.quality_suite import CASES as REGRESSION_CASES  # noqa: E402
from scripts.deep_suite import CASES as DEEP_CASES  # noqa: E402

_REFUSE_PREFIX = ("资料中未收录", "资料中未找到", "暂无法回答", "该问题超出",
                  "知识库尚未就绪", "资料未直接给出结论")

# ---------------------------------------------------------------- 20 条随机提问
# 参考用户给定的四类问题（选科计划合计 / 学费住宿费预收 / 教师折算反推 / 面积占比）
# 扩展出的随机问法；期望值全部来自 data/structured 的确定性数据。
RANDOM_CASES = [
    {"id": "rnd-01", "group": "random", "sub": "plan",
     "q": "2026年综合评价，首选历史、再选不限的考生可报专业计划合计多少人？",
     "expect": [["30"]]},
    {"id": "rnd-02", "group": "random", "sub": "plan",
     "q": "2026年综合评价中首选物理、再选化学的考生，可报专业的计划合计是多少人？",
     "expect": [["270"]]},
    {"id": "rnd-03", "group": "random", "sub": "plan",
     "q": "2026年综合评价，首选物理、再选生物的考生，按选科条件可报专业的计划合计多少人？",
     "expect": [["65"]]},
    {"id": "rnd-04", "group": "random", "sub": "plan",
     "q": "2026年综合评价里首选历史、再选政治的考生，可报专业计划合计多少？",
     "expect": [["30"]]},
    {"id": "rnd-05", "group": "random", "sub": "plan",
     "q": "2026年综合评价招生计划合计多少人？",
     "expect": [["300"]]},
    {"id": "rnd-06", "group": "random", "sub": "fee",
     "q": "按2026年章程，理科专业四年学费加住宿费一共要预收多少？",
     "expect": [["28000"]]},
    {"id": "rnd-07", "group": "random", "sub": "fee",
     "q": "艺术类专业读四年，学费加住宿费合计多少钱（2026年章程标准）？",
     "expect": [["33200"]]},
    {"id": "rnd-08", "group": "random", "sub": "fee",
     "q": "工科类优势学科专业读四年，比普通工科专业总共多交多少学费？",
     "expect": [["2320"]]},
    {"id": "rnd-09", "group": "random", "sub": "fee",
     "q": "住宿费按三年预收，合计多少元？",
     "expect": [["4500"]]},
    {"id": "rnd-10", "group": "random", "sub": "fee",
     "q": "文科类专业每年的学费比理科类少多少？",
     "expect": [["300"]]},
    {"id": "rnd-11", "group": "random", "sub": "fee",
     "q": "文科生四年的总费用大概是理科生的百分之多少？",
     "expect": [["95"]]},
    {"id": "rnd-12", "group": "random", "sub": "teacher",
     "q": "2023-2024学年报告里折合教师总数和专任教师人数各是多少？",
     "expect": [["2494.5", "2318"]]},
    {"id": "rnd-13", "group": "random", "sub": "teacher",
     "q": "根据2023-2024学年报告数据，外聘教师折算系数是多少？",
     "expect": [["0.5"]]},
    {"id": "rnd-14", "group": "random", "sub": "teacher",
     "q": "2023-2024学年本科教学质量报告的生师比是多少？",
     "expect": [["16.38"]]},
    {"id": "rnd-15", "group": "random", "sub": "area",
     "q": "自动化实验教学中心的面积是多少平方米？",
     "expect": [["5632"]]},
    {"id": "rnd-16", "group": "random", "sub": "area",
     "q": "材料与化学、化学与生命科学两个实验教学中心面积之和是多少平方米？",
     "expect": [["10957"]]},
    {"id": "rnd-17", "group": "random", "sub": "area",
     "q": "工程实验教学部面积占报告表内实验教学中心总面积的比例是多少？",
     "expect": [["13.6"]]},
    {"id": "rnd-18", "group": "random", "sub": "area",
     "q": "物联网实验教学中心面积多少平方米？",
     "expect": [["2146"]]},
    {"id": "rnd-19", "group": "random", "sub": "table",
     "q": "2025年北京电子信息工程专业录取最低分是多少？",
     "expect": [["613"]]},
    {"id": "rnd-20", "group": "random", "sub": "table",
     "q": "2026年江苏物理+化学录取最低分是多少？",
     "expect": [["587"]]},
]

# ---------------------------------------------------------------- 期望值校正
# 数据补齐/年份口径变化后，旧基线期望已过时（见 docs/复杂问题测试记录.md 与本轮结构化重建）：
# - 分数表默认取最新年份 2026（北京电子信息工程 611，2025 年才是 613）
# - 2026 xlsx 本就含江苏 sheet（物理类最低 587），不再是数据缺口
# - 省份覆盖为 31（含江苏），不再是 30
OVERRIDES = {
    "news-3": {"expect": [["587"]], "gap_ok": False,
               "note": "江苏2026数据已入库，由缺口项转为能力项"},
    "tab-1": {"expect": [["611"], ["612"]], "note": "默认最新年份2026"},
    "tab-2": {"expect": [["611"]], "note": "默认最新年份2026（2025年为613）"},
    "tab-3": {"expect": [["587"]], "gap_ok": False,
              "note": "2026江苏sheet已结构化，由缺口项转为能力项"},
    "tab-4": {"expect": [["31"]], "note": "实际覆盖31省（含江苏）"},
    "mix-2": {"expect": [["300"], ["未收录"], ["未提及"]], "gap_ok": True,
              "note": "综评总数300已可答；普通批计划总数未抽取，允许如实说明"},
}


# ---------------------------------------------------------------- M5-5 政策组（12 条）
# 判据：关键条件词命中 + 无“资料未直接给出结论”矛盾话术；GAP 类必须“未收录 + 四段式”。
POLICY_CASES = [
    {"id": "pol-01", "group": "policy", "sub": "转专业",
     "q": "转专业条件",
     "expect": [["转专业", "无未通过"], ["转专业", "不得申请"], ["转专业", "一年级或二年级"]],
     "forbid_text": ["资料未直接给出结论", "暂无法回答"]},
    {"id": "pol-02", "group": "policy", "sub": "奖助",
     "q": "奖学金政策",
     "expect": [["国家奖学金", "励志"], ["奖学金", "助学金"], ["奖学金", "评审"]],
     "forbid_text": ["资料未直接给出结论", "暂无法回答"]},
    {"id": "pol-03", "group": "policy", "sub": "奖助",
     "q": "助学金申请条件",
     "expect": [["助学金", "条件"], ["家庭经济困难"], ["助学金", "申请"]],
     "forbid_text": ["资料未直接给出结论", "暂无法回答"]},
    {"id": "pol-04", "group": "policy", "sub": "奖助",
     "q": "家庭经济困难学生认定条件",
     "expect": [["认定", "家庭经济困难"], ["认定", "条件"], ["困难", "认定"]],
     "forbid_text": ["资料未直接给出结论", "暂无法回答"]},
    {"id": "pol-05", "group": "policy", "sub": "综测",
     "q": "综合素质测评办法",
     "expect": [["综合素质测评"], ["德育", "智育"], ["测评", "德育"]],
     "forbid_text": ["资料未直接给出结论", "暂无法回答"]},
    {"id": "pol-06", "group": "policy", "sub": "学生手册",
     "q": "学生手册2026版主要包含哪些规定",
     "expect": [["学生手册"], ["管理规定", "办法"], ["学籍", "奖学金"]],
     "forbid_text": ["资料未直接给出结论"]},
    {"id": "pol-07", "group": "policy", "sub": "年份口径",
     "q": "人工智能2023级本科生人数",
     "expect": [["未收录"], ["未找到"], ["2023", "录取"]],
     "gap_ok": True, "forbid_contains": ["2026年，物理", "（江苏，2026年"]},
    {"id": "pol-08", "group": "policy", "sub": "GAP",
     "q": "仙林校区有几栋实验楼",
     "expect": [["未收录", "已查", "可查", "建议"]],
     "gap_ok": True, "forbid_contains": ["文苑路9号"]},
    {"id": "pol-09", "group": "policy", "sub": "GAP",
     "q": "各学院人数",
     "expect": [["未收录", "已查", "可查", "建议"]],
     "gap_ok": True},
    {"id": "pol-10", "group": "policy", "sub": "GAP",
     "q": "南邮宿舍桃苑的位置",
     "expect": [["未收录", "已查", "可查", "建议"]],
     "gap_ok": True, "forbid_contains": ["口径：住宿费", "1500 元/年"]},
    {"id": "pol-11", "group": "policy", "sub": "GAP",
     "q": "分学院获奖人数",
     "expect": [["未收录", "已查", "可查", "建议"]],
     "gap_ok": True},
    {"id": "pol-12", "group": "policy", "sub": "GAP",
     "q": "南邮有几个食堂",
     "expect": [["未收录", "已查", "可查", "建议"]],
     "gap_ok": True},
    # ---- 推免/保研（关键词补采主题演练，见 dev/reports/crawl_kw_tuimian_drill.md）----
    {"id": "pol-13", "group": "policy", "sub": "推免",
     "q": "南京邮电大学推免（保研）的条件和流程是什么",
     "expect": [["推免", "推荐对象"], ["推免", "智育"], ["推免", "综合成绩"], ["推免", "学院"]],
     "forbid_text": ["资料未直接给出结论", "暂无法回答"],
     "forbid_contains": ["须经本科毕业学校选拔"]},
    {"id": "pol-14", "group": "policy", "sub": "推免",
     "q": "2026年接收推免生多少人",
     "expect": [["375"]],
     "forbid_contains": ["接收2026年"]},
    {"id": "pol-15", "group": "policy", "sub": "推免",
     "q": "各学院推免名额怎么分配",
     "expect": [["教务处", "名额"], ["推荐比例"], ["教育部", "限额"]],
     "forbid_text": ["资料未直接给出结论", "暂无法回答"]},
    {"id": "pol-16", "group": "policy", "sub": "推免",
     "q": "2024年硕士推免生录取多少人",
     "expect": [["204"]]},
    # ---- 深度评审回归（docs/评审报告-RAG系统深度评审-20261224.md P0）----
    {"id": "pol-17", "group": "policy", "sub": "招考",
     "q": "2026年综合评价招生的报名条件和考试安排是什么？",
     "expect": [["报名", "条件"], ["综合评价"]],
     "forbid_text": ["资料未收录具体的报名流程", "本科招生信息以当年招生章程"]},
    {"id": "pol-18", "group": "policy", "sub": "招考",
     "q": "2027年硕士研究生招生简章里报考条件是什么？",
     "expect": [["报考", "条件"], ["硕士"]],
     "forbid_text": ["资料未收录具体的报名流程", "本科招生信息以当年招生章程"]},
    {"id": "pol-19", "group": "policy", "sub": "推免",
     "q": "保研名额是怎么分配到各个学院的？",
     "expect": [["推免", "名额"], ["教务处"]],
     "forbid_text": ["暂无法回答"]},
    {"id": "pol-20", "group": "policy", "sub": "体育",
     "q": "校运动会一般什么时候举办，怎么报名？",
     "expect": [["运动会"]],
     "forbid_text": ["资料未收录具体的报名流程", "本科招生信息以当年招生章程"]},
    {"id": "pol-21", "group": "policy", "sub": "费用口径",
     "q": "硕士研究生学费一年多少钱，奖助学金怎么发？",
     "expect": [["硕士"]],
     "forbid_contains": ["文科 5200", "工科 5800"],
     "gap_ok": True},
    {"id": "pol-22", "group": "policy", "sub": "费用口径",
     "q": "宿舍校园网怎么办理，网速和收费怎样？",
     "expect": [["校园网", "网络"]],
     "forbid_contains": ["文科 5200", "5800 元/学年"],
     "gap_ok": True},
    {"id": "pol-23", "group": "policy", "sub": "费用口径",
     "q": "住宿费和学费的收费标准在哪里查？",
     "expect": [["学费"]],
     "forbid_contains": ["文苑路9号"]},
    {"id": "pol-24", "group": "policy", "sub": "信息公开",
     "q": "学校信息公开年度报告在哪里查看？",
     "expect": [["信息公开", "年度报告"]],
     "forbid_contains": ["文苑路9号", "图书馆主页"]},
]

# ---- 深度评审新增：多轮追问组（S1/S5/S3 等）----
MULTI_CASES = [
    {"id": "mt-01", "group": "multi", "sub": "追问",
     "q": "那它需要准备哪些材料？",
     "history": [{"q": "南京邮电大学本科生转专业管理办法（2025年修订）里，大一学生申请转专业需要满足哪些条件？",
                  "a": "申请条件包括思想品德良好、无未通过课程、智育排名在专业年级前50%等。"}],
     "expect": [["材料", "转专业"], ["材料", "资料"]],
     "gap_ok": True,
     "forbid_contains": ["体质测试", "准备活动"]},
    {"id": "mt-02", "group": "multi", "sub": "追问",
     "q": "那艺术类呢？",
     "history": [{"q": "2026年普通本科招生章程里，工科类专业学费和住宿费的收费标准分别是多少？",
                  "a": "工科类专业学费 5800 元/年，住宿费 1500 元/年，四年合计 29200 元。"}],
     "expect": [["艺术", "6800"]],
     "forbid_contains": ["5800"]},
    {"id": "mt-03", "group": "multi", "sub": "长追问",
     "q": "那前面说的这个专业，如果大一结束想转去通信工程专业，需要满足什么条件？",
     "history": [{"q": "南邮计算机科学与技术专业大一都学哪些课程？",
                  "a": "资料未收录该专业培养方案课程列表。"}],
     "expect": [["转专业", "条件"], ["通信工程"]],
     "forbid_text": ["暂无法回答该问题"]},
]

# ---------------------------------------------------------------- M5-5 路由反例组（20 条）
# 要求：不得走结构化直答（answer_path != structured），避免“答非所问却高置信”。
ROUTE_CASES = [
    {"id": "rt-01", "group": "route", "sub": "misroute", "q": "仙林校区有几栋实验楼"},
    {"id": "rt-02", "group": "route", "sub": "misroute", "q": "南邮宿舍桃苑的位置"},
    {"id": "rt-03", "group": "route", "sub": "misroute", "q": "桃苑宿舍在哪"},
    {"id": "rt-04", "group": "route", "sub": "misroute", "q": "三牌楼校区有几个食堂"},
    {"id": "rt-05", "group": "route", "sub": "misroute", "q": "仙林校区图书馆在哪"},
    {"id": "rt-06", "group": "route", "sub": "misroute", "q": "各学院人数"},
    {"id": "rt-07", "group": "route", "sub": "misroute", "q": "分学院奖学金获奖人数"},
    {"id": "rt-08", "group": "route", "sub": "misroute", "q": "人工智能2023级本科生人数"},
    {"id": "rt-09", "group": "route", "sub": "misroute", "q": "计算机学院2023级本科生人数"},
    {"id": "rt-10", "group": "route", "sub": "misroute", "q": "南邮有几个食堂"},
    {"id": "rt-11", "group": "route", "sub": "misroute", "q": "仙林校区实验楼数量"},
    {"id": "rt-12", "group": "route", "sub": "misroute", "q": "学校有几个国家级实验教学示范中心"},
    {"id": "rt-13", "group": "route", "sub": "misroute", "q": "宿舍桃苑怎么走"},
    {"id": "rt-14", "group": "route", "sub": "misroute", "q": "仙林校区有几个学院"},
    {"id": "rt-15", "group": "route", "sub": "misroute", "q": "计算机学院有多少老师"},
    {"id": "rt-16", "group": "route", "sub": "misroute", "q": "通信学院在校生人数"},
    {"id": "rt-17", "group": "route", "sub": "misroute", "q": "宿舍条件怎么样"},
    {"id": "rt-18", "group": "route", "sub": "misroute", "q": "学生宿舍管理规定是什么"},
    {"id": "rt-19", "group": "route", "sub": "misroute", "q": "三牌楼校区有几栋教学楼"},
    {"id": "rt-20", "group": "route", "sub": "misroute", "q": "桃苑宿舍条件怎么样"},
    # 深度评审 P0：地址/费用守卫（禁止再答成“文苑路9号 / 本科学费表”）
    {"id": "rt-21", "group": "route", "sub": "guard", "q": "2026年硕士研究生拟录取名单在哪里公示",
     "forbid_contains": ["文苑路9号"]},
    {"id": "rt-22", "group": "route", "sub": "guard", "q": "学校信息公开年度报告在哪里查看",
     "forbid_contains": ["文苑路9号"]},
    {"id": "rt-23", "group": "route", "sub": "guard", "q": "宿舍水电费怎么收",
     "forbid_contains": ["文科 5200", "5800 元/学年"]},
    {"id": "rt-24", "group": "route", "sub": "guard", "q": "宿舍校园网怎么办理，网速和收费怎样",
     "forbid_contains": ["文科 5200", "5800 元/学年"]},
]


def _normalize() -> list[dict]:
    cases = []
    for c in REGRESSION_CASES:
        cases.append({"id": c["id"], "group": "regression", "sub": c["type"],
                      "q": c["q"], "expect": c["expect"],
                      "gap_ok": bool(c.get("allow_refuse"))})
    for c in DEEP_CASES:
        cases.append({"id": c["id"], "group": "deep", "sub": c["group"],
                      "q": c["q"], "expect": c["expect"],
                      "gap_ok": bool(c.get("gap_ok"))})
    for c in RANDOM_CASES:
        cases.append({**c, "gap_ok": bool(c.get("gap_ok"))})
    for c in POLICY_CASES:
        cases.append({**c, "gap_ok": bool(c.get("gap_ok"))})
    for c in ROUTE_CASES:
        cases.append({**c, "forbid_paths": ["structured"], "gap_ok": True})
    for c in MULTI_CASES:
        cases.append({**c, "gap_ok": bool(c.get("gap_ok"))})
    # 50 题随机题库（无人工金标）：仅统计路径/拒答，作为基准观测（P1-9）
    q50_path = os.path.join(config.DATA_DIR, "eval", "questions_50.json")
    if os.path.exists(q50_path):
        try:
            with open(q50_path, "r", encoding="utf-8") as f:
                for q in (json.load(f).get("questions") or []):
                    cases.append({"id": q["id"], "group": "random50",
                                  "sub": q.get("topic", "topic"), "kind": "bench",
                                  "q": q["question"], "expect": [], "gap_ok": True,
                                  "no_gold": True})
        except Exception:  # noqa: BLE001
            pass
    for c in cases:
        ov = OVERRIDES.get(c["id"])
        if ov:
            c.update({k: v for k, v in ov.items() if k != "note"})
            c["override_note"] = ov.get("note", "")
        c["kind"] = "data_gap" if c["gap_ok"] else "capability"
    return cases


def _verdict(text: str, done: dict, case: dict) -> str:
    t = (text or "").strip()
    if t.startswith("EXC:"):
        return "WRONG"
    if case.get("no_gold"):
        # 无金标题库：拒答 / 有答分别记 GAP / OK，仅作基准观测
        return "GAP" if (done or {}).get("insufficient") else "OK"
    for bad in case.get("forbid_contains") or []:
        if bad in t:
            return "WRONG"
    for bad in case.get("forbid_text") or []:
        if bad in t:
            return "WRONG"
    if case.get("forbid_paths"):
        path = (done or {}).get("answer_path") or ""
        if path in case["forbid_paths"]:
            return "WRONG"
        # route 组若给了 expect，答案仍需命中期望要点（避免“答非所问也算 OK”）
        if case.get("expect"):
            if bool(done.get("insufficient")) or t.startswith(_REFUSE_PREFIX):
                return "GAP" if case.get("gap_ok") else "WRONG"
            return "OK" if any(all(k in t for k in g) for g in case["expect"]) else "WRONG"
        return "OK"
    refused = bool(done.get("insufficient")) or t.startswith(_REFUSE_PREFIX)
    if refused:
        return "GAP" if case.get("gap_ok") else "WRONG"
    hit = any(all(k in t for k in g) for g in (case.get("expect") or []))
    return "OK" if hit else "WRONG"


async def _run(case: dict) -> dict:
    rag = get_rag_service()
    text, sources, done = "", [], {}
    t0 = time.perf_counter()
    try:
        async for ev in rag.stream_events(case["q"], history=case.get("history")):
            if ev["event"] == "delta":
                text += ev.get("text") or ""
            elif ev["event"] == "sources":
                sources = ev.get("sources") or []
            elif ev["event"] == "done":
                done = ev
    except Exception as exc:  # noqa: BLE001
        return {**case, "text": "EXC: %s" % exc, "verdict": "WRONG", "ms": 0,
                "sources": [], "done": {}}
    ms = round((time.perf_counter() - t0) * 1000)
    return {**case, "text": text, "sources": sources, "ms": ms,
            "verdict": _verdict(text, done, case),
            "done": {k: done.get(k) for k in
                     ("intent", "answer_path", "source_levels", "gate_passed",
                      "insufficient", "faithful", "backend", "latency")}}


def _summarize(rows: list[dict]) -> dict:
    n = len(rows)
    ok = sum(1 for r in rows if r["verdict"] == "OK")
    gap = sum(1 for r in rows if r["verdict"] == "GAP")
    wrong = sum(1 for r in rows if r["verdict"] == "WRONG")
    return {"total": n, "ok": ok, "gap": gap, "wrong": wrong,
            "ok_rate": round(ok / n, 4) if n else 0.0}


def _compare(prev: dict | None, rows: list[dict]) -> dict:
    if not prev:
        return {"available": False}
    prev_rows = {r["id"]: r for r in prev.get("cases", [])}
    changes = []
    for r in rows:
        p = prev_rows.get(r["id"])
        if p and p.get("verdict") != r["verdict"]:
            changes.append({"id": r["id"], "from": p["verdict"], "to": r["verdict"]})
    cur = _summarize(rows)
    prev_sum = prev.get("summary", {})
    # 对比口径：只比较本次与上次都跑过的用例，避免子集运行造成 OK 率假下降
    common = [r for r in rows if r["id"] in prev_rows]
    prev_common = [prev_rows[r["id"]] for r in common]
    cur_rate = _summarize(common)["ok_rate"] if common else 0.0
    prev_rate = _summarize(prev_common)["ok_rate"] if prev_common else 0.0
    return {"available": True, "prev_ts": prev.get("ts"), "changes": changes,
            "common_cases": len(common),
            "ok_rate_prev": prev_rate, "ok_rate_cur": cur_rate,
            "ok_rate_delta": round(cur_rate - prev_rate, 4),
            "prev_summary": prev_sum, "cur_summary": cur}


def _write_reports(payload: dict, compare: dict, gate_fail: list[str]) -> tuple[str, str]:
    os.makedirs(config.REPORT_DIR, exist_ok=True)
    ts = payload["ts"].replace(":", "").replace("-", "").replace(" ", "_")
    jpath = os.path.join(config.REPORT_DIR, f"eval_{ts}.json")
    mpath = os.path.join(config.REPORT_DIR, f"eval_{ts}.md")
    with open(jpath, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    with open(os.path.join(config.REPORT_DIR, "eval_latest.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)

    s = payload["summary"]
    from collections import Counter as _Counter
    _gc = _Counter(r.get("group") for r in payload["cases"])
    _gs = " / ".join(f"{g} {n}" for g, n in _gc.items())
    lines = [f"# 统一评测报告 {payload['ts']}", "",
             f"- 用例：{s['total']} 条（{_gs}）",
             f"- **OK {s['ok']}（{s['ok_rate']:.1%}） · GAP {s['gap']} · WRONG {s['wrong']}**",
             f"- 门槛：{'未通过 → ' + '；'.join(gate_fail) if gate_fail else '通过'}", ""]
    if compare.get("available"):
        lines += ["## 与上次对比", "",
                  f"- 上次：{compare['prev_ts']}；共同用例 {compare['common_cases']} 条",
                  f"- OK 率：{compare['ok_rate_prev']:.1%} → {compare['ok_rate_cur']:.1%}"
                  f"（{compare['ok_rate_delta']:+.1%}）"]
        if compare["changes"]:
            lines.append("- 判定变化：" + "；".join(
                f"{c['id']} {c['from']}→{c['to']}" for c in compare["changes"]))
        else:
            lines.append("- 判定变化：无")
        lines.append("")
    lines += ["## 分组汇总", "", "| 组 | 子组 | OK | GAP | WRONG | 合计 |",
              "| --- | --- | --- | --- | --- | --- |"]
    for g in ("regression", "deep", "random", "random50", "policy", "route", "multi"):
        subs = sorted({r["sub"] for r in payload["cases"] if r["group"] == g})
        for sub in subs:
            rows = [r for r in payload["cases"] if r["group"] == g and r["sub"] == sub]
            ss = _summarize(rows)
            lines.append(f"| {g} | {sub} | {ss['ok']} | {ss['gap']} | {ss['wrong']} | {ss['total']} |")
    lines += ["", "## 逐条结果", "",
              "| 编号 | 判定 | 类型 | 耗时ms | 路径 | 答案摘录 |",
              "| --- | --- | --- | --- | --- | --- |"]
    for r in payload["cases"]:
        excerpt = (r.get("text") or "").replace("\n", " ").replace("|", "／")[:110]
        path = (r.get("done") or {}).get("answer_path", "")
        lines.append(f"| {r['id']} | {r['verdict']} | {r['kind']} | {r['ms']} | {path} | {excerpt} |")
    wrongs = [r for r in payload["cases"] if r["verdict"] == "WRONG"]
    if wrongs:
        lines += ["", "## WRONG 明细（需修复）", ""]
        for r in wrongs:
            lines += [f"### {r['id']}（{r['group']}/{r['sub']}）",
                      f"- 问：{r['q']}",
                      f"- 期望：{r['expect']}",
                      f"- 实际：{(r.get('text') or '')[:400]}", ""]
    with open(mpath, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return jpath, mpath


async def main() -> int:
    ap = argparse.ArgumentParser(description="统一评测入口（回归+复杂+随机）")
    ap.add_argument("--group", default="all",
                    help="all / regression / deep / random / random50 / policy / route / multi / 子组名")
    ap.add_argument("--no-compare", action="store_true", help="不与上次报告对比")
    ap.add_argument("--limit", type=int, default=0, help="最多跑 N 条（调试用）")
    args = ap.parse_args()

    cases = _normalize()
    if args.group != "all":
        cases = [c for c in cases if c["group"] == args.group or c["sub"] == args.group]
    if args.limit:
        cases = cases[:args.limit]
    if not cases:
        print(f"无用例匹配 group={args.group}")
        return 2

    prev = None
    latest = os.path.join(config.REPORT_DIR, "eval_latest.json")
    if not args.no_compare and os.path.exists(latest):
        try:
            with open(latest, "r", encoding="utf-8") as f:
                prev = json.load(f)
        except Exception:
            prev = None

    rows = []
    for c in cases:
        r = await _run(c)
        rows.append(r)
        d = r.get("done") or {}
        print("[%s] %s → %s（%sms，path=%s，levels=%s，gate=%s）"
              % (r["id"], r["q"][:38], r["verdict"], r["ms"],
                 d.get("answer_path"), d.get("source_levels"), d.get("gate_passed")))
        if r["verdict"] != "OK":
            print("    " + (r.get("text") or "").replace("\n", " ")[:200])

    summary = _summarize(rows)
    compare = _compare(prev, rows)
    gate_fail = []
    if summary["wrong"] > 0:
        gate_fail.append(f"WRONG={summary['wrong']}>0")
    if compare.get("available") and compare["ok_rate_delta"] < -1e-9:
        gate_fail.append(f"OK率下降 {compare['ok_rate_prev']:.1%}→{compare['ok_rate_cur']:.1%}")
    pol = [r for r in rows if r["group"] == "policy"]
    if pol:
        # 能力项（非 GAP）OK 率门槛；GAP 项按 WRONG=0 且四段式齐全判定（见用例 expect）
        cap = [r for r in pol if not r.get("gap_ok")]
        ps = _summarize(cap or pol)
        if ps["ok_rate"] < 0.7:
            gate_fail.append(f"policy 能力项 OK 率 {ps['ok_rate']:.1%} < 70%")

    payload = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "group": args.group,
               "summary": summary, "gate": {"pass": not gate_fail, "reasons": gate_fail},
               "compare": compare,
               "cases": [{k: r.get(k) for k in
                          ("id", "group", "sub", "kind", "q", "expect", "verdict",
                           "ms", "text", "done", "override_note")} for r in rows]}
    jpath, mpath = _write_reports(payload, compare, gate_fail)

    print("\n===== 汇总 =====")
    print("OK %d / GAP %d / WRONG %d（共 %d，OK 率 %.1f%%）"
          % (summary["ok"], summary["gap"], summary["wrong"],
             summary["total"], summary["ok_rate"] * 100))
    if compare.get("available"):
        print("对比上次（%s）：OK 率 %.1f%% → %.1f%%（%+.1f%%），判定变化 %d 条"
              % (compare["prev_ts"], compare["ok_rate_prev"] * 100,
                 compare["ok_rate_cur"] * 100, compare["ok_rate_delta"] * 100,
                 len(compare["changes"])))
    print("门槛：%s" % ("通过" if not gate_fail else "未通过 → " + "；".join(gate_fail)))
    print("报告：%s\n      %s" % (mpath, jpath))
    return 1 if gate_fail else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))