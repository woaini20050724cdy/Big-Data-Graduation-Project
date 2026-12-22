# -*- coding: utf-8 -*-
"""意图识别：判断用户问题属于哪一类，供 RAG 路由选择作答策略。

规则优先（0.6B 做意图分类不可靠），优先级：
meta > oos > calc > table > numeric > list > factual > overview > unknown
"""
import re

_META = ("你能做什么", "你是谁", "你会什么", "能干什么", "能做什么", "帮助")
_CALC = ("合计", "占比", "比例", "反推", "上浮", "乘以", "折合")
_TABLE = ("录取", "分数线", "最低分", "最高分")
_NUMERIC = ("多少", "几人", "几个", "几年", "多少分", "多少人")
_LIST = ("哪些", "包括", "负责", "有什么", "分别", "列举")
_FACTUAL = ("是什么", "哪一年", "谁", "何时", "哪")
_OVERVIEW = ("是什么", "介绍", "怎么样", "简介", "概况")

# 校园主题词（用于区分 factual / overview，以及判断是否越界）
_TOPIC = ("校训", "校史", "校区", "招生", "学费", "住宿", "专业", "教师", "学生",
          "图书", "就业", "考研", "章程", "录取", "分数", "计划", "宿舍", "食堂",
          "课程", "教务", "实验", "学院", "校长", "领导", "精神", "校歌", "校徽",
          "综合评价", "生师比", "外聘", "实验室", "面积", "更名", "成立", "地址",
          "电话", "邮箱", "奖学金", "助学金", "社团", "军训", "报到", "开学")

# 明显与校园无关的主题（越界）
_OOS = ("天气", "电影", "旅游", "游戏", "股票", "彩票", "外卖", "房价")

LABELS = {
    "meta": "元问题（能力说明）",
    "oos": "越界问题（应拒答）",
    "calc": "计算题",
    "table": "表格/数值查表",
    "numeric": "数值抽取",
    "list": "列举题",
    "factual": "事实题",
    "overview": "概述题",
    "unknown": "未分类（通用 RAG）",
}


def has_topic(query):
    return any(t in (query or "") for t in _TOPIC)


def classify_intent(query):
    """返回意图标签：meta/oos/calc/table/numeric/list/factual/overview/unknown。"""
    q = (query or "").strip()
    if not q:
        return "unknown"
    if any(k in q for k in _META):
        return "meta"
    if any(k in q for k in _OOS) and not has_topic(q):
        return "oos"
    if any(k in q for k in _CALC):
        return "calc"
    if any(k in q for k in _TABLE):
        return "table"
    if any(k in q for k in _NUMERIC):
        return "numeric"
    if any(k in q for k in _LIST):
        return "list"
    if any(k in q for k in _FACTUAL) and has_topic(q):
        return "factual"
    if any(k in q for k in _OVERVIEW):
        return "overview"
    return "unknown"


_LLM_PROMPT = (
    "判断问题类别，只输出一个英文标签（factual/numeric/list/table/calc/overview/meta/oos），不要解释。\n"
    "例：\n"
    "问题：南邮校训是什么？\n标签：factual\n"
    "问题：南邮有哪些校区？\n标签：list\n"
    "问题：南邮专任教师多少人？\n标签：numeric\n"
    "问题：南邮各专业录取分数线是多少？\n标签：table\n"
    "问题：南邮综合评价计划合计多少人？\n标签：calc\n"
    "问题：南邮是211吗？\n标签：factual\n"
    "问题：{query}\n标签："
)

_LLM_LABELS = ("factual", "numeric", "list", "table", "calc", "overview", "meta", "oos")


def classify_intent_llm(query, llm=None):
    """由大模型判断意图；返回标签，输出不可解析时返回 None。"""
    if llm is None:
        from .llm import get_llm
        llm = get_llm()
    raw = llm.generate("", _LLM_PROMPT.format(query=query), max_tokens=16)
    t = (raw or "").strip().lower()
    for lab in _LLM_LABELS:
        if lab in t:
            return lab
    return None


def classify_intent_hybrid(query, llm=None):
    """规则优先，规则无法判断时由大模型兜底（0.6B 下最稳）。"""
    rule = classify_intent(query)
    if rule != "unknown":
        return rule
    lab = None
    try:
        lab = classify_intent_llm(query, llm)
    except Exception:
        lab = None
    return lab or "unknown"


def classify_intent_mode(query, llm=None, mode=None):
    """按 config.INTENT_MODE 选择分类策略：rule / hybrid / llm。"""
    import config
    mode = mode or getattr(config, "INTENT_MODE", "hybrid")
    if mode == "rule":
        return classify_intent(query)
    if mode == "llm":
        lab = None
        try:
            lab = classify_intent_llm(query, llm)
        except Exception:
            lab = None
        return lab or classify_intent(query)
    return classify_intent_hybrid(query, llm)
