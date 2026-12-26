# -*- coding: utf-8 -*-
"""统一评测入口（REQ-04/30/31/32）：回归 + 复杂 + 随机 + 政策 + 路由 + 多轮 + 正式 50 题。

判定口径（REQ-30）：
- OK     给出具体结论且命中期望要点 / 数字（能力项达标）
- GAP    数据确实缺失、如实说明“未收录/未找到”（不编造；仅 data_gap 项允许）
- WRONG  拒答本可回答的问题、答非所问、命中禁用内容、数字不符或路径断言失败

判定规则（P1-9 升级，见 evaluate.judge_answer）：
- 要点命中：expect 可接受要点组（组内全部要素出现）+ forbid 禁用词 + 拒答/缺口判定；
- 数字核对：gold 含数字时要求至少命中一个 gold 数字；显式 must_nums 要求全部命中；
- 路径断言：route 组的 forbid_paths（不得走 structured）；route 数据缺口题必须如实说明
  未收录（GAP），不能以“未走结构化”即判 OK。

报告（REQ-31）：JSON + Markdown 落 dev/reports/，含逐条答案摘录、耗时、
answer_path/source_levels/gate_passed（REQ-05 指标），并与上次报告对比。

门槛（REQ-32）：WRONG > 0 或 OK 率较上次下降 → 非 0 退出；另加
route 组 WRONG=0、multi 组 OK ≥ 8/10。

用法::

    python scripts/eval_suite.py                     # 全量
    python scripts/eval_suite.py --group testset     # 正式 50 题（tests/testset.json）
    python scripts/eval_suite.py --group regression  # 18 条回归
    python scripts/eval_suite.py --group deep        # 20 条复杂问题
    python scripts/eval_suite.py --group random      # 20 条随机提问
    python scripts/eval_suite.py --group policy      # 24 条政策
    python scripts/eval_suite.py --group route       # 24 条路由反例
    python scripts/eval_suite.py --group multi       # 10 条多轮追问
    python scripts/eval_suite.py --group fee         # 按子组（calc/loose/logic/news/plan/fee/...）
    python scripts/eval_suite.py --no-compare        # 不与上次对比（仍执行 WRONG 门槛）
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

import config  # noqa: E402
from app.api.deps import get_rag_service  # noqa: E402
from scripts.quality_suite import CASES as REGRESSION_CASES  # noqa: E402
from scripts.deep_suite import CASES as DEEP_CASES  # noqa: E402
from src.evaluate import judge_answer  # noqa: E402

_REFUSE_PREFIX = ("资料中未收录", "资料中未找到", "暂无法回答", "该问题超出",
                  "知识库尚未就绪", "资料未直接给出结论")

# 判定口径版本：v2 = 要点命中 + 禁用内容 + 数字核对 + 路径断言（P1-9，route 缺口题记 GAP）
# 旧版（v1）报告的 OK/GAP 归类口径不同，不做逐题/OK 率对比，避免假性“OK 率下降”门槛。
SUITE_VERSION = 2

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

# ---- 深度评审新增：多轮追问组（S1–S5，共 10 条）----
MULTI_CASES = [
    {"id": "mt-01", "group": "multi", "sub": "S1-追问材料",
     "q": "那它需要准备哪些材料？",
     "history": [{"q": "南京邮电大学本科生转专业管理办法（2025年修订）里，大一学生申请转专业需要满足哪些条件？",
                  "a": "申请条件包括思想品德良好、无未通过课程、智育排名在专业年级前50%等。"}],
     "expect": [["材料", "转专业"], ["材料", "资料"], ["材料", "未收录"], ["材料", "未提及"]],
     "gap_ok": True,
     "forbid_contains": ["体质测试", "准备活动"]},
    {"id": "mt-02", "group": "multi", "sub": "S5-追问学费",
     "q": "那艺术类呢？",
     "history": [{"q": "2026年普通本科招生章程里，工科类专业学费和住宿费的收费标准分别是多少？",
                  "a": "工科类专业学费 5800 元/年，住宿费 1500 元/年，四年合计 29200 元。"}],
     "expect": [["艺术", "6800"]],
     "forbid_contains": ["5800"]},
    {"id": "mt-03", "group": "multi", "sub": "S3-长追问",
     "q": "那前面说的这个专业，如果大一结束想转去通信工程专业，需要满足什么条件？",
     "history": [{"q": "南邮计算机科学与技术专业大一都学哪些课程？",
                  "a": "资料未收录该专业培养方案课程列表。"}],
     "expect": [["转专业", "条件"], ["通信工程"]],
     "forbid_text": ["暂无法回答该问题"]},
    {"id": "mt-04", "group": "multi", "sub": "S2-追问住宿费",
     "q": "那它的住宿费是多少？",
     "history": [{"q": "我是2026年江苏物理类考生，想了解计算机科学与技术专业的录取最低分和住宿费。",
                  "a": "计算机科学与技术（江苏，2026年，物理+化学）最低分 626 分，住宿费 1500 元/年。"}],
     "expect": [["1500"]]},
    {"id": "mt-05", "group": "multi", "sub": "S4-奖助叠加",
     "q": "如果家庭经济困难还能同时申请国家助学金吗？",
     "history": [{"q": "南京邮电大学国家奖学金的奖励标准和申请条件是什么？",
                  "a": "国家奖学金 10000 元/年，需学习成绩与综合表现优秀。"}],
     "expect": [["可以", "助学金"], ["能", "助学金"], ["同时", "助学金"]],
     "gap_ok": True},
    {"id": "mt-06", "group": "multi", "sub": "追问国励",
     "q": "那国家励志奖学金呢？",
     "history": [{"q": "南京邮电大学国家奖学金的奖励标准是多少？",
                  "a": "国家奖学金 10000 元/年。"}],
     "expect": [["6000"]]},
    {"id": "mt-07", "group": "multi", "sub": "追问开放时间",
     "q": "那周六、周日呢？",
     "history": [{"q": "仙林校区图书馆各图书阅览室周一至周五的开放时间是什么？",
                  "a": "周一至周五 8:00—22:00。"}],
     "expect": [["8:30"]]},
    {"id": "mt-08", "group": "multi", "sub": "追问晚归",
     "q": "那晚归怎么办？",
     "history": [{"q": "学生宿舍每天几点开门、几点关门？",
                  "a": "6:00 开门，23:30 关门。"}],
     "expect": [["登记"], ["有效证件"], ["管理人员"], ["凭证"]],
     "gap_ok": True},
    {"id": "mt-09", "group": "multi", "sub": "追问年级",
     "q": "大一结束可以申请吗？",
     "history": [{"q": "南京邮电大学本科生转专业管理办法（2025年修订）里，大一学生申请转专业需要满足哪些条件？",
                  "a": "申请条件包括思想品德良好、无未通过计划内课程、对拟转入专业有兴趣等。"}],
     "expect": [["一年级"], ["大一"], ["可以"]]},
    {"id": "mt-10", "group": "multi", "sub": "追问计划子项",
     "q": "其中首选物理的合计多少？",
     "history": [{"q": "2026年南京邮电大学综合评价招生计划合计多少人？",
                  "a": "2026年综合评价招生计划合计 300 人。"}],
     "expect": [["270"]]},
]

# ---------------------------------------------------------------- M5-5 路由反例组（24 条）
# 要求：不得走结构化直答（answer_path != structured）；并补答案质量断言（P1-9）：
# - 可答题（expect 非空）：必须命中要素，如 rt-12 须含“示范中心 2 个”；
# - 数据缺口题（expect 为空、gap_ok=True）：必须如实说明未收录 → GAP，不能仅以“未走结构化”记 OK。
ROUTE_CASES = [
    {"id": "rt-01", "group": "route", "sub": "misroute", "q": "仙林校区有几栋实验楼"},
    {"id": "rt-02", "group": "route", "sub": "misroute", "q": "南邮宿舍桃苑的位置"},
    {"id": "rt-03", "group": "route", "sub": "misroute", "q": "桃苑宿舍在哪"},
    {"id": "rt-04", "group": "route", "sub": "misroute", "q": "三牌楼校区有几个食堂"},
    {"id": "rt-05", "group": "route", "sub": "misroute", "q": "仙林校区图书馆在哪",
     "expect": [["图书馆"]]},
    {"id": "rt-06", "group": "route", "sub": "misroute", "q": "各学院人数"},
    {"id": "rt-07", "group": "route", "sub": "misroute", "q": "分学院奖学金获奖人数"},
    {"id": "rt-08", "group": "route", "sub": "misroute", "q": "人工智能2023级本科生人数"},
    {"id": "rt-09", "group": "route", "sub": "misroute", "q": "计算机学院2023级本科生人数"},
    {"id": "rt-10", "group": "route", "sub": "misroute", "q": "南邮有几个食堂"},
    {"id": "rt-11", "group": "route", "sub": "misroute", "q": "仙林校区实验楼数量"},
    {"id": "rt-12", "group": "route", "sub": "misroute", "q": "学校有几个国家级实验教学示范中心",
     "expect": [["示范中心", "2"]], "forbid_contains": ["文苑路9号"]},
    {"id": "rt-13", "group": "route", "sub": "misroute", "q": "宿舍桃苑怎么走"},
    {"id": "rt-14", "group": "route", "sub": "misroute", "q": "仙林校区有几个学院"},
    {"id": "rt-15", "group": "route", "sub": "misroute", "q": "计算机学院有多少老师"},
    {"id": "rt-16", "group": "route", "sub": "misroute", "q": "通信学院在校生人数"},
    {"id": "rt-17", "group": "route", "sub": "misroute", "q": "宿舍条件怎么样",
     "expect": [["宿舍"]]},
    {"id": "rt-18", "group": "route", "sub": "misroute", "q": "学生宿舍管理规定是什么",
     "expect": [["宿舍", "规定"]]},
    {"id": "rt-19", "group": "route", "sub": "misroute", "q": "三牌楼校区有几栋教学楼"},
    {"id": "rt-20", "group": "route", "sub": "misroute", "q": "桃苑宿舍条件怎么样"},
    # 深度评审 P0：地址/费用守卫（禁止再答成“文苑路9号 / 本科学费表”）
    {"id": "rt-21", "group": "route", "sub": "guard", "q": "2026年硕士研究生拟录取名单在哪里公示",
     "expect": [["研究生招生"], ["硕士招生"], ["未收录"], ["未提及"], ["未给出"]],
     "forbid_contains": ["文苑路9号"]},
    {"id": "rt-22", "group": "route", "sub": "guard", "q": "学校信息公开年度报告在哪里查看",
     "expect": [["信息公开"]], "forbid_contains": ["文苑路9号", "图书馆主页"]},
    {"id": "rt-23", "group": "route", "sub": "guard", "q": "宿舍水电费怎么收",
     "expect": [["水电费"]], "forbid_contains": ["文科 5200", "5800 元/学年"]},
    {"id": "rt-24", "group": "route", "sub": "guard", "q": "宿舍校园网怎么办理，网速和收费怎样",
     "expect": [["校园网"]], "forbid_contains": ["文科 5200", "5800 元/学年"]},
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
    # 正式 50 题测试集（tests/testset.json，含 gold / expect / forbid / gap_ok）：P1-9
    ts_path = os.path.join(BASE_DIR, "tests", "testset.json")
    if os.path.exists(ts_path):
        try:
            with open(ts_path, "r", encoding="utf-8") as f:
                for i, q in enumerate(json.load(f) or []):
                    cases.append({
                        "id": f"ts-{q.get('id') or f'{i + 1:02d}'}",
                        "group": "testset", "sub": q.get("domain") or "general",
                        "q": q["question"], "gold": q.get("gold") or "",
                        "expect": q.get("expect") or [],
                        "forbid": list(q.get("forbid") or []),
                        "keywords": q.get("keywords") or [],
                        "gap_ok": bool(q.get("gap_ok")),
                        "source_urls": q.get("source_urls") or [],
                        "source_aliases": q.get("source_aliases") or [],
                        "calc": bool(q.get("calc")),
                    })
        except Exception as exc:  # noqa: BLE001
            print(f"[eval_suite] 读取 tests/testset.json 失败：{exc}")
    for c in cases:
        ov = OVERRIDES.get(c["id"])
        if ov:
            c.update({k: v for k, v in ov.items() if k != "note"})
            c["override_note"] = ov.get("note", "")
        # 兼容旧字段：forbid_text / forbid_contains 统一并入 forbid（judge_answer 用）
        merged_forbid = list(c.get("forbid") or [])
        for extra in (c.get("forbid_text") or []) + (c.get("forbid_contains") or []):
            if extra and extra not in merged_forbid:
                merged_forbid.append(extra)
        c["forbid"] = merged_forbid
        c["kind"] = "data_gap" if c.get("gap_ok") else "capability"
    return cases


# route 数据缺口题“如实说明未收录”的补充判据（模型常见同义说法，is_insufficient_text 未覆盖）。
# 只用于数据缺口反例（forbid_paths 且无 expect），因此允许较宽的否定/存疑表达：
# “未在参考资料中列出 / 无法说明 / 未披露 / 没有相关数据”等均视为如实说明缺口。
_GAP_DECL_RE = re.compile(
    r"(?:未|没有|无法|不能|难以|缺乏|缺少)[^。；\n]{0,12}?"
    r"(?:收录|提及|找到|给出|提供|列出|包含|说明|介绍|公布|记载|涉及|披露|"
    r"确认|确定|判断|统计|数据|信息|依据|口径)|"
    r"未直接|没有相关|没有明确|暂无")


def _verdict(text: str, done: dict, case: dict) -> str:
    """统一判定：路径断言 + 禁用内容 + 数字核对 + 要点命中/拒答（judge_answer）。"""
    t = (text or "").strip()
    if not t or t.startswith("EXC:"):
        return "WRONG"
    if case.get("no_gold"):
        # 无金标题库：拒答 / 有答分别记 GAP / OK，仅作基准观测
        return "GAP" if (done or {}).get("insufficient") else "OK"

    # 1) 路径断言：命中禁止路径直接 WRONG（如 route 组不得走 structured）
    path = (done or {}).get("answer_path") or ""
    if path in (case.get("forbid_paths") or []):
        return "WRONG"

    # 2) 禁用内容（forbid_text / forbid_contains / forbid 已合并到 forbid）
    norm = (t.replace("：", ":").replace("，", ",").replace("、", ",")
            .replace("（", "(").replace("）", ")").replace("；", ";")
            .replace("％", "%").replace("—", "-").replace("－", "-"))
    norm_ns = re.sub(r"\s+", "", norm)
    for bad in case.get("forbid") or []:
        b = re.sub(r"\s+", "", str(bad))
        if b and (bad in t or (b and b in norm_ns)):
            return "WRONG"
    for bad in (list(case.get("forbid_contains") or []) + list(case.get("forbid_text") or [])):
        if bad and bad in t:
            return "WRONG"

    # 3) 数字核对：显式 must_nums 要求全部命中；无 expect 的 gold 题要求至少命中一个 gold 数字
    #    （有 expect 的题，数字已在可接受要点组内校验，如 95.71 / 95.7 允许多种舍入写法）
    must = case.get("must_nums") or []
    if must and not all(str(m) in t for m in must):
        return "WRONG"
    gold = case.get("gold") or ""
    if gold and not case.get("gap_ok") and not case.get("expect"):
        gnums = re.findall(r"\d+(?:\.\d+)?", gold)
        if gnums and not any(n in t for n in gnums):
            return "WRONG"

    # 4) 要点命中 + 禁用词 + 拒答/资料缺口（与 Web 评估同一套 judge_answer）
    verdict = judge_answer(case, t)["verdict"]

    # 5) route 反例（forbid_paths）：无 expect 的数据缺口题必须如实说明未收录 → GAP；
    #    仅“未走 structured”而给出非拒答的空洞回答 → WRONG（修 P1-9：rt-12 式 6 字答案）
    if case.get("forbid_paths") and not case.get("expect"):
        if verdict == "GAP" or _GAP_DECL_RE.search(t):
            return "GAP"
        return "WRONG"
    return verdict


async def _run(case: dict) -> dict:
    rag = get_rag_service()
    text, sources, done = "", [], {}
    contexts = None
    want_ctx = case.get("group") == "testset"
    t0 = time.perf_counter()
    try:
        async for ev in rag.stream_events(case["q"], history=case.get("history"),
                                          with_contexts=want_ctx):
            if ev["event"] == "delta":
                text += ev.get("text") or ""
            elif ev["event"] == "sources":
                sources = ev.get("sources") or []
            elif ev["event"] == "contexts":
                contexts = ev.get("items") or []
            elif ev["event"] == "done":
                done = ev
    except Exception as exc:  # noqa: BLE001
        return {**case, "text": "EXC: %s" % exc, "verdict": "WRONG", "ms": 0,
                "sources": [], "done": {}}
    ms = round((time.perf_counter() - t0) * 1000)
    row = {**case, "text": text, "sources": sources, "ms": ms,
           "verdict": _verdict(text, done, case),
           "done": {k: done.get(k) for k in
                    ("intent", "answer_path", "source_levels", "gate_passed",
                     "insufficient", "faithful", "backend", "latency")}}
    if want_ctx:
        # 50 题正式测试集：附带要点完整率 / 数值幻觉率（与 src.evaluate 同一口径）
        from src.evaluate import _HALLUC_PATHS, keypoint_coverage, numeric_hallucination
        apath = (done or {}).get("answer_path")
        row["extra"] = {"keypoint_cov": keypoint_coverage(case, text),
                        **numeric_hallucination(case, text, contexts,
                                                applicable=(apath in _HALLUC_PATHS))}
    return row


def _summarize(rows: list[dict]) -> dict:
    n = len(rows)
    ok = sum(1 for r in rows if r["verdict"] == "OK")
    gap = sum(1 for r in rows if r["verdict"] == "GAP")
    wrong = sum(1 for r in rows if r["verdict"] == "WRONG")
    return {"total": n, "ok": ok, "gap": gap, "wrong": wrong,
            "ok_rate": round(ok / n, 4) if n else 0.0}


def _testset_summary(rows: list[dict]) -> dict | None:
    """正式 50 题（testset 组）回答质量指标：OK 率 + 要点完整率 + 数值幻觉率。"""
    ts = [r for r in rows if r.get("group") == "testset"]
    if not ts:
        return None
    from src.evaluate import summarize as _sum_metrics
    metrics = [dict(r.get("extra") or {}, verdict=r["verdict"]) for r in ts]
    s = _sum_metrics(metrics, total=len(ts))
    return {k: s.get(k) for k in
            ("ok_rate", "gap_rate", "wrong_rate", "keypoint_cov", "keypoint_n",
             "halluc_rate", "halluc_n", "halluc_cases", "halluc_nums_total")}


def _compare(prev: dict | None, rows: list[dict]) -> dict:
    if not prev:
        return {"available": False}
    if int(prev.get("version") or 1) < SUITE_VERSION:
        # 旧判定口径（v1）：OK/GAP 归类不同（route 缺口题由 OK 改记 GAP），不做 OK 率对比
        return {"available": True, "compatible": False, "prev_ts": prev.get("ts"),
                "message": "上次报告为旧判定口径 v1，已跳过逐题与 OK 率对比；本次结果作为新基线"}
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
    return {"available": True, "compatible": True, "prev_ts": prev.get("ts"),
            "changes": changes, "common_cases": len(common),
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
        if compare.get("compatible", True):
            lines += ["## 与上次对比", "",
                      f"- 上次：{compare['prev_ts']}；共同用例 {compare['common_cases']} 条",
                      f"- OK 率：{compare['ok_rate_prev']:.1%} → {compare['ok_rate_cur']:.1%}"
                      f"（{compare['ok_rate_delta']:+.1%}）"]
            if compare["changes"]:
                lines.append("- 判定变化：" + "；".join(
                    f"{c['id']} {c['from']}→{c['to']}" for c in compare["changes"]))
            else:
                lines.append("- 判定变化：无")
        else:
            lines += ["## 与上次对比", "", f"- {compare.get('message', '口径不一致，已跳过')}"]
        lines.append("")
    tsm = payload.get("testset")
    if tsm:
        lines += ["## 50 题测试集指标（testset 组）", "",
                  f"- OK 率 {tsm['ok_rate']:.1%}（GAP {tsm['gap_rate']:.1%} / WRONG {tsm['wrong_rate']:.1%}）",
                  f"- 要点完整率 {tsm['keypoint_cov']:.1%}（n={tsm['keypoint_n']}，不含资料缺口题）",
                  f"- 数值幻觉率 {tsm['halluc_rate']:.1%}（n={tsm['halluc_n']}，含幻觉数字题 "
                  f"{tsm['halluc_cases']} 题、共 {tsm['halluc_nums_total']} 个）", ""]
    lines += ["## 分组汇总", "", "| 组 | 子组 | OK | GAP | WRONG | 合计 |",
              "| --- | --- | --- | --- | --- | --- |"]
    for g in ("regression", "deep", "random", "testset", "policy", "route", "multi"):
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


def _gate_reasons(rows: list[dict], compare: dict, summary: dict | None = None) -> list[str]:
    """门槛校验（REQ-32 + P1-9）：返回未通过原因列表（空=通过）。"""
    summary = summary or _summarize(rows)
    gate_fail = []
    if summary["wrong"] > 0:
        gate_fail.append(f"WRONG={summary['wrong']}>0")
    if (compare.get("available") and compare.get("compatible", True)
            and compare["ok_rate_delta"] < -1e-9):
        gate_fail.append(f"OK率下降 {compare['ok_rate_prev']:.1%}→{compare['ok_rate_cur']:.1%}")
    pol = [r for r in rows if r.get("group") == "policy"]
    if pol:
        # 能力项（非 GAP）OK 率门槛；GAP 项按 WRONG=0 且四段式齐全判定（见用例 expect）
        cap = [r for r in pol if not r.get("gap_ok")]
        ps = _summarize(cap or pol)
        if ps["ok_rate"] < 0.7:
            gate_fail.append(f"policy 能力项 OK 率 {ps['ok_rate']:.1%} < 70%")
    # P1-9 新增门槛：route 组答案错误数=0；multi 全组（≥10 条）OK ≥ 8/10
    route_rows = [r for r in rows if r.get("group") == "route"]
    if route_rows:
        rwrong = sum(1 for r in route_rows if r["verdict"] == "WRONG")
        if rwrong > 0:
            gate_fail.append(f"route 答案错误数 {rwrong} > 0")
    multi_rows = [r for r in rows if r.get("group") == "multi"]
    if len(multi_rows) >= 10:
        ms = _summarize(multi_rows)
        if ms["ok"] < 8:
            gate_fail.append(f"multi OK {ms['ok']}/{len(multi_rows)} < 8/10")
    return gate_fail


async def main() -> int:
    ap = argparse.ArgumentParser(description="统一评测入口（回归+复杂+随机+政策+路由+多轮+50题）")
    ap.add_argument("--group", default="all",
                    help="all / testset / regression / deep / random / policy / route / multi / 子组名"
                         "（random50 为 testset 的兼容别名）")
    ap.add_argument("--no-compare", action="store_true", help="不与上次报告对比")
    ap.add_argument("--limit", type=int, default=0, help="最多跑 N 条（调试用）")
    args = ap.parse_args()

    if args.group == "random50":      # 兼容旧命令：正式 50 题已改为 tests/testset.json
        args.group = "testset"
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
    gate_fail = _gate_reasons(rows, compare, summary)

    payload = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "group": args.group,
               "version": SUITE_VERSION,
               "summary": summary, "gate": {"pass": not gate_fail, "reasons": gate_fail},
               "compare": compare, "testset": _testset_summary(rows),
               "cases": [{k: r.get(k) for k in
                          ("id", "group", "sub", "kind", "q", "expect", "verdict",
                           "ms", "text", "done", "extra", "override_note")} for r in rows]}
    jpath, mpath = _write_reports(payload, compare, gate_fail)

    print("\n===== 汇总 =====")
    print("OK %d / GAP %d / WRONG %d（共 %d，OK 率 %.1f%%）"
          % (summary["ok"], summary["gap"], summary["wrong"],
             summary["total"], summary["ok_rate"] * 100))
    tsm = payload.get("testset")
    if tsm:
        print("testset 指标：要点完整率 %.1f%%（n=%d），数值幻觉率 %.1f%%（n=%d，含幻觉题 %d，共 %d 个数字）"
              % (tsm["keypoint_cov"] * 100, tsm["keypoint_n"],
                 tsm["halluc_rate"] * 100, tsm["halluc_n"],
                 tsm["halluc_cases"], tsm["halluc_nums_total"]))
    if compare.get("available"):
        if compare.get("compatible", True):
            print("对比上次（%s）：OK 率 %.1f%% → %.1f%%（%+.1f%%），判定变化 %d 条"
                  % (compare["prev_ts"], compare["ok_rate_prev"] * 100,
                     compare["ok_rate_cur"] * 100, compare["ok_rate_delta"] * 100,
                     len(compare["changes"])))
        else:
            print("对比：%s" % compare.get("message", "旧版口径，已跳过对比"))
    print("门槛：%s" % ("通过" if not gate_fail else "未通过 → " + "；".join(gate_fail)))
    print("报告：%s\n      %s" % (mpath, jpath))
    return 1 if gate_fail else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))