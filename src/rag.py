# -*- coding: utf-8 -*-
"""RAG 公共能力（检索 → 引用上下文 → 提示词 → 后处理等纯函数）+ 兼容门面。

- 业务流水线唯一实现在 ``app/services/rag_service.py::RAGService``；
  本模块末尾的 ``RAGPipeline`` 已改为委托该服务的同步兼容门面（P2-4），不再保留第二套实现；
- 保留数据来源（每块带 URL）；
- 正确处理“信息不足”：以原始稠密余弦相似度(绝对置信度)判低时不强答，避免幻觉；
- 两级降级兜底：稠密向量不可用 -> BM25；大模型不可用 -> 抽取式回答；
- 支持流式生成与引用标注。
"""
import asyncio
import logging
import os
import re
import threading
import time

import config

from .retriever import tokenize
from .llm import clean_answer

log = logging.getLogger("rag")

_UNSET = object()

# 元问题（问助手本身能干什么）——直接作答，不必检索/生成
_CAPABILITY_PATTERNS = (
    "你能做什么", "你可以做什么", "你能干嘛", "你会什么", "你是什么", "你是谁",
    "介绍你自己", "你的功能", "帮助", "怎么用", "使用说明", "能回答什么",
)

CAPABILITY_ANSWER = (
    "我是南京邮电大学校园信息问答助手，依据学校公开网站（学校概况、招生、本科教学、"
    "图书馆、学生事务、规章制度等）的资料作答，并标注参考来源。你可以问我：\n"
    "· 学校概况：校训、校史、校区、办学定位等；\n"
    "· 招生：各专业招生计划、录取分数等；\n"
    "· 教学与办事：教务处、图书馆、学生事务等指南；\n"
    "资料里有明确记载的我会给出准确答案并标注来源；资料未直接收录的，我会说明情况并尽量给出一般性建议或官方查询入口，不编造具体数字。"
)


def is_capability_query(query: str) -> bool:
    q = (query or "").strip()
    return any(p in q for p in _CAPABILITY_PATTERNS)


# 拒答四段式：结论（缺什么）/ 已查（核对过的页面）/ 可查（最接近原文或官方入口）/ 建议（能答的问法）
DEFAULT_SUGGESTIONS = (
    "学校概况（校区地址、校训、办学性质）",
    "招生录取（分省分专业分数、招生章程、学费标准）",
    "教学与办事（转专业、学籍、图书馆、学生事务）",
)


def build_refusal(missing="与该问题直接相关的信息", titles=None, hint="",
                  suggestions=None):
    """统一拒答话术（四段式），以“资料中未收录”开头，便于评测与前端识别。"""
    lines = [f"资料中未收录{missing}。"]
    if titles:
        clean = [t for t in dict.fromkeys(titles) if t][:3]
        lines.append("已查：" + "、".join(f"《{t}》" for t in clean) + " 等相关页面，均未见对应记载。")
    else:
        lines.append("已查：已核对知识库中的学校概况、招生与学生事务相关页面，均未见对应记载。")
    if hint:
        lines.append("可查：" + hint + "。")
    sugg = suggestions or DEFAULT_SUGGESTIONS
    lines.append("建议：可以改问：" + "；".join(sugg[:3]) + "。")
    return "\n".join(lines)

# 网页导航/功能样板行特征，抽取式回答时剔除
_BOILER_RE = re.compile(
    r"(首页|大图切换|分享至|上一篇|下一篇|最新文章|最热文章|相关文章|"
    r"返回顶部|版权所有|Copyright|浏览次数|发布时间|文章来源|热门标签|"
    r"更多>>|点击量|浏览量|技术支持|"
    r"©|ALL\s+RIGHTS\s+RESERVED|Rights\s+Reserved|苏ICP备|苏公网安备|ICP备)")

# 列表/条款/编号行开头：短行但属于结构行，不与上一行碎片合并
_LINE_START_RE = re.compile(
    r"^(?:第[一二三四五六七八九十百]+[条章节]|[一二三四五六七八九十]+[、.]|"
    r"\d+[.、．)）]|[（(]?[一二三四五六七八九十\d]+[)）]|[·•\-*])")


def _flatten_text(text: str) -> str:
    """把网页/PDF 抽取时被硬换行切碎的行拼回完整句子。

    docs.jsonl 里存在「1959 / 年 / 2 / 月原邮电部…」这类碎片行，
    直接按换行切句会得到“月原邮电部…”残句；这里把长度 ≤4 且无句末标点的
    碎片行并入相邻行（数字/西文间补空格），长行保持独立。
    """
    lines = [ln.strip() for ln in (text or "").split("\n")]
    out: list[str] = []
    buf = ""
    for ln in lines:
        if not ln:
            if buf:
                out.append(buf)
                buf = ""
            continue
        is_frag = (len(ln) <= 4 and not re.search(r"[。！？；]$", ln)
                   and not _LINE_START_RE.match(ln))
        if buf:
            sep = "" if (re.search(r"[\u4e00-\u9fff]$", buf)
                         and re.search(r"^[\u4e00-\u9fff]", ln)) else " "
            buf = buf + sep + ln
            if not is_frag:
                out.append(buf)
                buf = ""
        elif is_frag:
            buf = ln
        else:
            out.append(ln)
    if buf:
        out.append(buf)
    return "\n".join(out)

SYSTEM_PROMPT = (
    "你是南京邮电大学校园信息问答助手。只依据【参考资料】作答，按纯文本三段式输出，列表统一用“· ”，不用 Markdown：\n"
    "结论：一句话直接回答，写清准确数字、名称与年份。\n"
    "要点：换行写“要点：”，再用 2~4 行“· ”列依据、出处与时间。\n"
    "补充：仅当有紧密相关内容时写 1~2 句；没有则省略。\n"
    "要求：资料有相关信息就必须作答，只覆盖一部分时先答已知部分再说明缺口并给官方查询入口；"
    "严禁以“暂无法回答/资料中未收录”开头；不编造资料中没有的精确事实；"
    "引用具体数字或条款时在句末标 [n]；不写“根据资料/综上所述”等套话，不复述问题、不重复句子；"
    "总长 150~350 字（要求详细时按题意）。"
)

# 低覆盖/无直接命中时的“答案优先”提示词：不发拒答模板，改给一般性答复 + 可操作建议
GUIDANCE_PROMPT = (
    "你是南京邮电大学校园信息问答助手。本次【参考资料】覆盖不足，仍须给出可操作的帮助。"
    "按纯文本三段式输出（结论：/要点：/补充：），列表用“· ”，不用 Markdown：\n"
    "结论：能确认的给确认信息；不能确认的写“资料未直接收录该细则”并给通常做法，"
    "严禁以“暂无法回答/资料中未收录”开头。\n"
    "要点：2~4 行写出负责部门、常用系统/网站、一般步骤或材料；确有相关线索才标 [n]。\n"
    "补充：写“以上为一般性信息，请以南京邮电大学官方最新通知为准。”\n"
    "不编造具体数字、日期或条款号；总长 150~300 字。"
)

# 意图感知的提示词变体（在通用提示词后追加作答要求；与 SYSTEM_PROMPT 不重复格式约束）
_INTENT_HINTS = {
    "factual": "本题是事实题：先给准确结论，再补 1~3 条依据，150~250 字，不要只写一句话。",
    "numeric": "本题是数值题：先给“数字+单位+口径”（统计时间/范围），再补 2~3 条相关数据或出处，120~220 字。",
    "list": "本题是列举题：先给总数，再逐项“名称：一句话说明”；资料不全时注明缺项，200~350 字。",
    "overview": "本题是概述题：分 3~5 点写（办学定位、历史沿革、规模、学科、校区），250~450 字。",
    "table": "本题是查表题：先给数值，再说明表名与口径（省份/批次/专业/年份），附 1~2 条相邻数据，120~250 字。",
    "calc": "本题是计算题：先给结果（含单位），要点里逐行写算式与口径，补充里写注意事项，150~300 字。",
    "policy": (
        "本题是政策解读题：按三段式列出适用对象与核心门槛、全部申请条件/不得申请情形/办理流程与时间节点/"
        "名额或资助标准（逐条用“· ”，原样保留数字、比例、等级与限制，不得概括），"
        "并写明制度名称、版本日期与出处；400~800 字。"
    ),
    "oos": "本题超出资料范围：用 1~2 句说明能回答的校园主题范围即可。",
    "compound": (
        "本题含多个诉求：用“1. 2. 3.”逐项作答，每项给准确数据/条款与口径；"
        "未覆盖项写“该项资料未收录”，不要用一项代替其他项。"
    ),
}


_FACTUAL_FEWSHOT = (
    "\n示例：\n问：南邮校训是什么？\n"
    "答：结论：南京邮电大学校训是“厚德、弘毅、求是、笃行”八个字。\n"
    "要点：\n"
    "· 厚德：出自《易经·坤卦》，意为增厚美德、容载万物。\n"
    "· 弘毅：出自《论语·泰伯》，指心胸宽广、意志坚强。\n"
    "补充：校风为“勤奋、求实、进取、创新”，南邮精神为“信达天下 自强不息”。"
)


def prompt_for(intent, include_fewshot: bool = True):
    base = SYSTEM_PROMPT
    hint = _INTENT_HINTS.get(intent)
    text = base + ("\n" + hint if hint else "")
    if intent == "factual" and include_fewshot:
        text += _FACTUAL_FEWSHOT
    return text


def _norm_url(u):
    """URL 归一化：统一 http/https、去掉末尾斜杠，用于来源去重。"""
    return (u or "").strip().replace("https://", "http://").rstrip("/")


def _source_level(url: str) -> str:
    """来源权威层级：L1 学校官网 > L2 省考试院 > L3 阳光高考 > L4 新职业网 > L5 其他。"""
    from urllib.parse import urlparse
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


_UUID_TITLE_RE = re.compile(r"^[0-9a-fA-F][0-9a-fA-F-]{10,}(\.[A-Za-z0-9]+)?$")


def build_context(results):
    """把检索结果组装成带编号的上下文。

    - **上下文保留全部分块**（同一页面的多个块都要送给模型，否则会漏掉关键句）；
    - **引用编号与来源表统一**（P0）：编号按来源（同一 URL/附件只占一个编号）分配，
      同一页面的多个块共用同一个 [n]，模型句末的 [n] 与来源表第 n 条一一对应；
    - **来源表按 URL/附件去重**（避免同一页面在引用里重复显示）；
    - 来源带 domain/level/crawled_at，哈希文件名优先显示可读中文标题。
    """
    from urllib.parse import urlparse
    lines = []
    sources = []
    url_ids = {}
    for doc, score in results:
        title = doc.get("title") or doc.get("url", "")
        if _UUID_TITLE_RE.match(title) and doc.get("source_title"):
            title = doc["source_title"]
        url = doc.get("url", "")
        local_path = doc.get("local_path", "")
        key = _norm_url(url) or local_path or f"doc:{doc.get('id', '')}"
        sid = url_ids.get(key)
        if sid is None:
            sid = len(sources) + 1
            url_ids[key] = sid
            sources.append({"id": sid, "title": title,
                            "url": url,
                            "local_path": local_path,
                            "is_file": doc.get("is_file", False),
                            "score": round(score, 4),
                            "category": doc.get("category", ""),
                            "domain": doc.get("source_domain")
                            or (urlparse(url).hostname or "").lower(),
                            "level": doc.get("source_level") or _source_level(url),
                            "crawled_at": doc.get("crawled_at", "")})
        lines.append(f"[{sid}]（来源：{title}）\n{doc['text']}")
    return "\n\n".join(lines), sources


# 新闻/活动类句子（抽取兜底时避开，避免把“南邮举行…”当答案）
_NEWS_RE = re.compile(r"(举行|举办|召开|圆满|开幕|落幕|调研|走访|来访|讲座|报告会|座谈会|"
                      r"慰问|看望|莅临|出席|荣获|喜获|表彰|颁奖)")


def extract_sentences(query, text, max_len=400):
    """从资料原文中抽取与问题最相关的句子，并剔除网页导航/标题样板，供降级回答使用。"""
    # 泛词（学校名/“学校”等）与虚词不参与重叠计算，避免任何句子都“沾边”
    q_terms = set(tokenize(query)) - _GENERIC_TERMS - _QUERY_STOP
    is_count = bool(re.search(r"几个|多少|几人|几种|几座|几栋|几幢|几间|几层", query))
    is_year = bool(re.search(r"哪一?年|哪年|几几年|何时|什么时候", query or ""))
    _YEAR_EVENTS = ("更名", "改名", "成立", "建校", "创办", "创建", "合并", "建立", "组建",
                    "升格", "迁址", "定名", "设立", "并入", "开始")
    q_events = [w for w in _YEAR_EVENTS if w in (query or "")]
    parts = re.split(r"(?<=[。！？；])|\n", _flatten_text(text or ""))
    scored = []
    for p in parts:
        p = p.strip()
        if len(p) < 6:
            continue
        if _BOILER_RE.search(p):
            continue
        # 短的活动/新闻标题句不作为答案
        if _NEWS_RE.search(p) and len(p) < 40:
            continue
        # 页面标题/列表行（无标点，且以“统计/一览表/通知/…”结尾）不作为答案
        if (not re.search(r"[。！？；，,]", p)
                and re.search(r"(统计|一览表|通知|公告|名单|目录|方案|办法|细则|规定|说明)$", p)):
            continue
        # CSV/表格行（逗号多、无句末标点）不作为答案
        if p.count(",") >= 4 and not re.search(r"[。！？]", p):
            continue
        # 表单说明/备注样板不作为答案
        if re.match(r"^(注|备注|说明)\s*[:：]", p) or "表格一式" in p:
            continue
        # FAQ 问句（以问号结尾/以“问：”开头）不是答案
        if p.rstrip().endswith(("？", "?")) or re.match(r"^(问|Q|Q\s*[:：])", p):
            continue
        # 公文/活动句（签字盖章、报送、抽奖、慰问等）通常不含答案
        if re.search(r"(签字盖章|报送|抽奖|慰问|欢送|表彰大会|动员会)", p):
            continue
        # 机构职责句：问题本身不是问职责时，跳过（避免“招生代码”答成“招生委员会职责”）
        if re.search(r"(职责|职能)", p) and not re.search(r"职责|负责|职能|做什么|干什么", query):
            continue
        # 数量类问题：会议/协议/决定/活动类句子通常不含“数量”答案，跳过
        if is_count and re.search(r"(会议|协议|纪要|续签|决定|表决|部署|座谈|研讨"
                                  r"|活动|赠饮|伴手礼|教师节|节日|庆祝|抽奖|慰问)", p):
            continue
        overlap = sum(1 for t in tokenize(p) if len(t) >= 2 and t in q_terms)
        if overlap <= 0:
            continue  # 与问题毫无交集的句子不作为答案（避免“答非所问”）
        scored.append((overlap, p))
    if not scored:
        return ""
    # 只取“最高重叠”的句子；数量类问题优先含数字的句子
    if is_count:
        scored.sort(key=lambda x: (x[0] + (0.5 if re.search(r"\d|[一二三四五六七八九十]", x[1]) else 0)),
                    reverse=True)
    elif is_year:
        # 年份类问题（哪一年更名/何时成立）：优先含 4 位年份且命中事件词的句子
        with_year = [x for x in scored if re.search(r"(?:19|20)\d{2}", x[1])]
        if with_year:
            with_year.sort(key=lambda x: (x[0] + (2 if any(w in x[1] for w in q_events) else 0)),
                           reverse=True)
            return with_year[0][1][:max_len]
        scored.sort(key=lambda x: x[0], reverse=True)
    else:
        scored.sort(key=lambda x: x[0], reverse=True)
    best = max(o for o, _ in scored)
    picked = [p for o, p in scored if o >= best][:2]
    return "\n".join(picked)[:max_len]


def source_ref(doc):
    """来源展示：附件→本地文件路径，网页→URL。"""
    if doc.get("is_file") and doc.get("local_path") and getattr(config, "SHOW_LOCAL_SOURCE", True):
        return f"本地文件：{doc['local_path']}"
    return doc.get("url", "") or ""


_GENERIC_TERMS = {"南京邮电大学", "南邮", "学校", "我校", "贵校"}
# 泛化词/疑问词：几乎所有政策题都会带，不能当作“资料是否覆盖”的判据
# （此前“转专业条件”因“条件”未剔除而被门控误拒）
_GENERIC_TERMS |= {
    "条件", "政策", "要求", "标准", "规定", "办法", "细则", "流程", "材料", "时间",
    "人数", "数量", "情况", "内容", "哪些", "什么", "如何", "怎么", "需要", "可以",
    "能否", "是否", "申请", "评审", "评定", "评选", "认定", "资格", "问题", "介绍",
    "说明", "具体", "详细", "相关", "主要", "基本", "一般", "分别", "包括", "以及",
    # 提问方式/入口类虚词（“在哪里查看/怎么办理/官网入口”不应成为门控判据）
    "查看", "查询", "查找", "哪里", "哪儿", "在哪", "入口", "方式", "途径", "网址",
    "网站", "官网", "链接", "办理", "获取", "下载", "告诉", "了解", "步骤", "流程",
    "哪些人", "怎么样", "什么时间", "什么时候",
}
# 查询中的虚词/疑问词（不参与重叠，否则"有/的/是"会让任何句子都沾边）
_QUERY_STOP = {"有", "的", "是", "吗", "呢", "了", "着", "过", "在", "和", "与", "及",
               "或", "个", "几", "多少", "什么", "怎么", "如何", "哪", "哪些", "请问",
               "能", "可以", "要", "会", "都", "也", "还", "就", "吧", "啊", "呀", "嘛",
               "还是", "或者", "一般", "大概", "大约"}


def core_terms(query):
    """查询核心词：剔除学校名、虚词与疑问词，只留可用于判相关的实词。"""
    toks = [t for t in tokenize(query or "")
            if len(t) >= 2 and t not in _GENERIC_TERMS and t not in _QUERY_STOP
            and t not in _STOP_TOKENS]
    return list(dict.fromkeys(toks))


# 门控时忽略的“语气/时间/假设”词：它们不影响资料是否覆盖该问题
_GATE_STOP = {"假设", "不变", "情况下", "按照", "根据", "当前", "目前", "以上", "如果",
              "最近", "近期", "最新", "现在", "如今", "最近几年"}

# 数量诉求词（几栋/多少座/多少人…）：命中主题词不够，还要有“数字+量词”的数值证据（P0）
_ASK_COUNT_RE = re.compile(
    r"(?:几|多少)\s*([栋幢座间个名人位所台辆门层类种套项条册部元亩])|数量|总数|几多")
_ASK_COUNT_UNITS = "栋幢座间个名人位所台辆门层类种套项条册部元亩"
_NUM_UNIT_RE = r"(?:\d[\d,]*(?:\.\d+)?|[一二两三四五六七八九十百千万]+)"


def _count_unit(query: str) -> str:
    """提取数量问句里的量词（几栋→栋、多少座→座），无法确定返回空串。"""
    m = re.search(r"(?:几|多少)\s*([" + _ASK_COUNT_UNITS + r"])", query or "")
    return m.group(1) if m else ""


def count_evidence(query: str, pool: str) -> dict:
    """数量类问题的“数值证据”检查（P0）。

    问“几栋/多少座/多少人”时，候选文本里必须出现『数字+量词』并与主题词同句；
    仅命中“仙林/校区/宿舍”这类主题词不算覆盖（避免用学生宿舍管理规定凑答案）。
    """
    q = query or ""
    if not _ASK_COUNT_RE.search(q):
        return {"required": False, "ok": True, "unit": "", "hits": 0}
    unit = _count_unit(q)
    themes = [t for t in core_terms(q)
              if t not in _GATE_STOP and len(t) >= 2
              and not re.fullmatch(r"(?:几|多少).+", t)
              and not re.fullmatch(r"[栋幢座间位所台辆层类套项条册]+", t)]
    text = pool or ""
    if not text:
        return {"required": True, "ok": False, "unit": unit, "hits": 0}
    pat = re.compile(_NUM_UNIT_RE + r"\s*" + re.escape(unit)) if unit else re.compile(_NUM_UNIT_RE)
    hits = 0
    for sent in re.split(r"[。！？；\n]", text):
        if not pat.search(sent):
            continue
        if not themes or any(t in sent for t in themes):
            hits += 1
    return {"required": True, "ok": hits > 0, "unit": unit, "hits": hits}


def relevance_gate(query, results, min_coverage=0.6, min_matched=3, intent=None):
    """相关性门控：dense 绝对分数对中文长句几乎没有区分度（无关问题也可达 0.68），
    因此改用「核心词在候选块中的覆盖率」判断资料是否覆盖该问题。

    用子串匹配而非分词精确匹配：jieba 对长问题会切出“学科专业”这类复合词，
    而资料里可能是“学科/专业”两段，精确匹配会误判为未覆盖。
    长问题天然含更多修饰词，覆盖率会被稀释，故补一条绝对命中数兜底。
    泛词（条件/政策/人数…）已在 core_terms 中剔除，剩余主题词命中即视为覆盖；
    policy 题放宽到 0.5。
    """
    terms = [t for t in core_terms(query) if t not in _GATE_STOP]
    if not terms:
        return {"ok": True, "coverage": 1.0, "terms": [], "matched": [],
                "count_required": False, "count_ok": None}
    pool = " ".join((doc.get("text") or "") for doc, _score in (results or []))
    matched = [t for t in terms if t in pool]
    cov = len(matched) / len(terms)
    ok = cov >= min_coverage or len(matched) >= min_matched
    if intent == "policy":
        ok = ok or cov >= 0.5 or (len(terms) <= 3 and len(matched) >= 1)
    # 问题只剩 1~2 个主题词时，命中其中任一个即算覆盖（避免 1/2=0.5 被 0.6 误拒）
    if len(terms) <= 2 and matched:
        ok = True
    # 数量类问题：必须有「数字+量词」且与主题词同句的数值证据（P0）
    ce = count_evidence(query, pool)
    if ok and ce["required"] and not ce["ok"]:
        # 统计/人数页本身就是数量证据（表格数字常无“人/栋”等量词，如“XX拟录取人数统计”）
        titles = " ".join((doc.get("title") or "") for doc, _ in (results or []))
        themes = [t for t in terms if not re.match(r"^(?:几|多少)", t)]
        if re.search(r"(人数|数量|统计|一览表)", titles) and any(t in titles for t in themes):
            ce = {**ce, "ok": True}
        else:
            ok = False
    return {"ok": ok, "coverage": round(cov, 2),
            "terms": terms, "matched": matched,
            "count_required": ce["required"],
            "count_ok": ce["ok"] if ce["required"] else None}


_NUM_STOP_TERMS = {"接收", "关于", "包括", "具有", "达到", "其中", "应该", "需要", "可以", "以及", "进行"}
_TOTAL_RE = re.compile(r"(?:总计|合计|共计|累计)\s*[:：]?\s*(\d[\d,]*)\s*(余|多)?\s*(人|名|个)?")


def numeric_extract(query, context, max_len=90):
    """数值题确定性抽取：只返回“主题词紧跟数字”的精确片段。

    例：专任教师2400余人、本科招生专业52个、三个校区。
    长词优先、要求数字紧跟主题词，避免把“教师中有…1人”“2026年新闻”当答案。
    计数题（多少/几人/总数）优先取句内“总计/合计 N 人”的统计口径。
    纯年份（“接收2026年”）不是数量，直接跳过。
    """
    _NUM_TERM_STOP = _NUM_STOP_TERMS | {
        "学院", "学校", "大学", "校区", "专业", "学生", "老师", "教师", "同学", "人数",
        "多少人", "多少", "总数", "规模", "今年", "去年", "明年", "目前", "现在", "入学"}
    q_terms = [t for t in tokenize(query)
               if t not in _STOP_TOKENS and t not in _GENERIC_TERMS and len(t) >= 2
               and t not in _NUM_TERM_STOP and not re.fullmatch(r"\d+", t)]
    if not q_terms:
        return None
    terms = sorted(set(q_terms), key=len, reverse=True)  # 长词优先
    want_person = bool(re.search(r"多少[人名生]|几人|几名|人数|学生数|在校生", query or ""))
    want_area = bool(re.search(r"面积|平方米", query or ""))
    want_money = bool(re.search(r"多少钱|金额|学费|住宿费|费用|收费|总费用", query or ""))
    ask_unit = _count_unit(query or "")   # 问“多少册/几栋/几人”时的目标量词
    _BAD_AFTER = "楼室厅号栋层座馆路"
    sents = [x.strip() for x in re.split(r"(?<=[。！？；])|\n", context or "") if x.strip()]
    # 限定词过滤（如“学术型硕士”不得取到“专业学位硕士 10000”）：先圈定满足限定词的句子
    q0 = query or ""
    qualifiers = [k for k in ("学术", "专业学位", "专业硕士", "专业型", "非全日制",
                              "博士", "硕士", "全日制") if k in q0]
    ban = []
    if "学术" in q0 and not any(k in q0 for k in ("专业学位", "专业硕士", "专业型")):
        ban += ["专业学位", "专业硕士", "专业型", "MPAcc"]
    if any(k in q0 for k in ("专业学位", "专业硕士", "专业型")) and "学术" not in q0:
        ban += ["学术型", "学术学位"]
    if "非全日制" not in q0 and "全日制" in q0:
        ban += ["非全日制"]

    def _qual_ok(sent: str) -> bool:
        if any(b in sent for b in ban):
            return False
        return all(qk in sent for qk in qualifiers) if qualifiers else True

    qualified = [s for s in sents if _qual_ok(s)]
    scan_sents = qualified if qualified else sents
    ask_count = bool(re.search(r"多少|几[个名人]?|总数|合计|共计|总计|规模|数量", query or ""))
    if ask_count and any(t in (context or "") for t in terms):
        for sent in scan_sents:
            if len(sent) < 4 or _BOILER_RE.search(sent):
                continue
            mt = _TOTAL_RE.search(sent)
            if mt:
                label = re.search(r"([\u4e00-\u9fff]{2,8})\s*(?:总计|合计|共计|累计)", sent)
                prefix = (label.group(1) if label else "总计")
                unit = mt.group(3) or ""
                if not unit and re.search(r"多少[人名]|人数|几人|几名", query or ""):
                    unit = "人"
                return (prefix + mt.group(1) + (mt.group(2) or "") + unit)[:max_len]
    for sent in scan_sents:
        if len(sent) < 5 or _BOILER_RE.search(sent):
            continue
        for t in terms:
            pat = (re.escape(t) + r"\s*[:：]?\s*(\d[\d,.]*)\s*(余|多)?\s*"
                   r"(万余册|余万册|万册|万余|余万|万|册|个|人|名|年|元|平方米|门|项|台|套|间|"
                   r"栋|幢|座|层|类|种|条|位|所|辆|部|亩|%|％)?")
            for m in re.finditer(pat, sent):
                # 局部限定窗口（表格式文本常把多行并成一句）：排除冲突口径，要求限定词就近出现
                if qualifiers or ban:
                    win = sent[max(0, m.start() - 16):m.start()] + t + m.group(1) \
                        + (m.group(3) or "") + sent[m.end():m.end() + 12]
                    if any(b in win for b in ban):
                        continue
                    if qualifiers and not all(qk in win for qk in qualifiers):
                        continue
                suffix = m.group(3) or ""
                # “接收2026年”这类 4 位年份+年 不是数量
                if suffix == "年" and re.fullmatch(r"(?:19|20)\d{2}", m.group(1)):
                    continue
                # 目标量词必须一致：问“多少册”时“规则2.”这类条款序号/无单位数字不是答案
                if ask_unit and suffix != ask_unit and not (ask_unit in ("人", "名") and suffix in ("人", "名")):
                    continue
                # 单位/量词必须与问题所求一致（人数→人/名；面积→平方米；金额→元）
                if want_person and suffix not in ("人", "名"):
                    continue
                if want_area and suffix not in ("平方米",):
                    continue
                if want_money and suffix not in ("元",):
                    continue
                # 数字后面紧跟“楼/室/号/栋/层/路”等是房号/门牌/地址，不是数量
                after = sent[m.end():m.end() + 2]
                if after and after[0] in _BAD_AFTER:
                    continue
                if not suffix and re.search(r"\d$", m.group(1)) and len(m.group(1)) >= 3 \
                        and re.search(r"[楼室号栋层]", sent[max(0, m.end() - 1):m.end() + 3]):
                    continue
                tail = ""
                if suffix in ("%", "％") and sent[m.end():m.end() + 2] == "以内":
                    tail = "以内"
                return (t + m.group(1) + (m.group(2) or "") + suffix + tail)[:max_len]
    return None


_SCHOOL_INTRO_CACHE = None


def _school_intro_text():
    """拼接「学校简介」页所有 chunk 正文 + 质量报告正文（用于确定性取数）。"""
    global _SCHOOL_INTRO_CACHE
    if _SCHOOL_INTRO_CACHE is None:
        import json as _json
        parts = []
        path = os.path.join(config.PROCESSED_DIR, "docs.jsonl")
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    try:
                        d = _json.loads(line)
                    except Exception:
                        continue
                    if "学校简介" in (d.get("title") or ""):
                        parts.append(d.get("text", ""))
        # 追加质量报告（若已下载），用于在校生等指标
        qr = os.path.join(config.RAW_DIR, "files", "quality_report.pdf.txt")
        if os.path.exists(qr):
            with open(qr, "r", encoding="utf-8", errors="ignore") as f:
                parts.append(f.read())
        # 哈希命名的质量报告 txt（新采集附件）同样纳入
        import glob as _glob
        for p in _glob.glob(os.path.join(config.RAW_DIR, "files", "*.txt")):
            if os.path.basename(p) == "quality_report.pdf.txt":
                continue
            try:
                with open(p, "r", encoding="utf-8", errors="ignore") as f:
                    t = f.read()
            except OSError:
                continue
            if "全日制在校生总人数" in t or "折合教师总数" in t:
                parts.append(t)
        _SCHOOL_INTRO_CACHE = "\n".join(parts)
    return _SCHOOL_INTRO_CACHE


_FULL_TEXT_CACHE = None


def _full_text():
    """拼接全部 chunk 正文（地址/电话等在招生网等页，需全文回退）。"""
    global _FULL_TEXT_CACHE
    if _FULL_TEXT_CACHE is None:
        import json as _json
        parts = []
        path = os.path.join(config.PROCESSED_DIR, "docs.jsonl")
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    try:
                        d = _json.loads(line)
                    except Exception:
                        continue
                    parts.append(d.get("text", ""))
        _FULL_TEXT_CACHE = "\n".join(parts)
    return _FULL_TEXT_CACHE


_ADMISSION_CACHE = None


def _admission_text():
    """拼接标题含“招生”的 chunk（招生办电话等从这里取更准）。"""
    global _ADMISSION_CACHE
    if _ADMISSION_CACHE is None:
        import json as _json
        parts = []
        path = os.path.join(config.PROCESSED_DIR, "docs.jsonl")
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    try:
                        d = _json.loads(line)
                    except Exception:
                        continue
                    if "本科招生" in (d.get("title") or ""):
                        parts.append(d.get("text", ""))
        _ADMISSION_CACHE = "\n".join(parts)
    return _ADMISSION_CACHE


# 具体学院/单位名（用于避免把学校级数字套用到学院/部门问题上）
_COLLEGE_RE = re.compile(r"[\u4e00-\u9fa5]{2,10}(学院|系|研究院|中心|部|处|馆)")
# 具体设施（快递点/食堂/宿舍…）——这类"在哪"问的不是学校地址
_FACILITY_RE = re.compile(r"(快递|食堂|宿舍|超市|银行|浴室|澡堂|校车|班车|停车|校门|"
                          r"教学楼|医院|打印|洗衣|饮水|健身|游泳|球场|操场|"
                          r"公寓|桃苑|梅苑|荷苑|柳苑|菊苑|实验楼|图书馆|体育馆)")
# 问句诉求守卫：只有明确问“地址/在哪”才答地址；只有问“数量”才走数量口径
_ADDRESS_Q_RE = re.compile(r"地址|在哪|哪里|哪儿|位置|怎么走|怎么去|位于|地点|门牌")
_COUNT_Q_RE = re.compile(r"几栋|几个|几座|几间|几层|几人|几个|多少栋|多少个|多少间|数量")


def school_fact(query):
    """学校级指标确定性抽取：从学校简介/质量报告正文正则取数（不依赖检索排序）。

    内置口语同义词（老师→专任教师、招多少个专业→招生专业、地址/电话 等），
    避免"有多少老师"这类问法因关键词不匹配而回退抓新闻。
    注意：**具体学院/单位的问题不套用学校级数字**（如"计算机学院教师人数"）。
    """
    if not query:
        return None
    q = query
    # 学院口径/多学院对比/占比问题不套用“全校在校生总人数”等学校级数字
    if re.search(r"(两院|各学院|每个学院|分学院|按学院|学院简介口径|学院概况口径)", q):
        return None
    # 具体学院/单位（计算机学院、通信学院、教务处、图书馆…）→ 不用学校整体数据
    # 例外：学校更名沿革（“由南京邮电学院更名为南京邮电大学”）里的“学院”是旧校名
    _rename_hist = bool(re.search(r"更名|改名", q)) and "南京邮电学院" in q
    if _COLLEGE_RE.search(q) and not _rename_hist and not re.search(r"全校|学校整体|学校共有|学校现有", q):
        return None
    # 具体设施（快递点/食堂/宿舍…）的“在哪/有没有”不套用学校地址规则
    if _FACILITY_RE.search(q) and "地址" not in q:
        return None
    text = _school_intro_text()
    checks = [
        # 教师人数：老师/教师 → 专任教师/教职工
        (("专任教师", "老师", "教师人数", "多少老师", "有多少老师", "师资数量"),
         [(r"专任教师\s*(\d[\d,]*)\s*余人", "专任教师{}余人"),
          (r"教职工\s*(\d[\d,]*)\s*余人", "教职工{}余人")], "intro"),
        # 招生专业数
        (("招生专业", "多少个专业", "招几个专业", "专业数", "多少专业"),
         [(r"招生专业\s*(\d[\d,]*)\s*个", "本科招生专业{}个")], "intro"),
        # 在校生
        (("在校学生", "在校生", "全日制在校", "多少学生", "学生人数", "总人数",
          "学生总数", "在校人数"),
         [(r"全日制在校生总人数为\s*(\d[\d,]*)\s*人", "全日制在校生总人数约{}人"),
          (r"在校学生\s*([\d.]+)\s*万余?人", "全日制在校学生约{}万余人")], "intro"),
        # 指定校区地址（问“三牌楼校区在哪儿”）——必须确实是问地址，不能“仙林校区有几个实验楼”也答地址
        (("仙林校区",),
         [(r"仙林校区地址[：:]\s*([^。\n]{4,30})", "仙林校区地址：{}")], "full"),
        (("三牌楼校区",),
         [(r"三牌楼校区地址[：:]\s*([^。\n]{4,30})", "三牌楼校区地址：{}")], "full"),
        (("锁金村校区",),
         [(r"锁金村校区地址[：:]\s*([^。\n]{4,30})", "锁金村校区地址：{}")], "full"),
        # 校训
        (("校训",),
         [(r"[“\"']([\u4e00-\u9fa5、]{4,24})[”\"']的校训", "校训：{}"),
          (r"校训[”\"']?\s*[，,：:]?\s*[“\"']?([\u4e00-\u9fa5、]{4,24})", "校训：{}")], "full"),
        # 校区
        (("校区",),
         [(r"(?:现有|设有)?([\u4e00-\u9fa5]{2,6}(?:、[\u4e00-\u9fa5]{2,6}){1,2})三个?校区",
           "校区：{}（共 3 个）"),
          (r"([\u4e00-\u9fa5]{2,6}校区[、及和][\u4e00-\u9fa5]{2,6}校区)", "校区：{}")], "intro"),
        # 前身/成立年份（避免"前身是南京邮电大学"这类幻觉）
        (("前身", "成立", "建校", "哪年"),
         [(r"前身是\s*([^。]{5,120})", "学校前身：{}"),
          (r"(\d{4})\s*年诞生", "学校起源于{}年")], "intro"),
        # 更名年份（“哪一年更名为南京邮电大学”）：从学校沿革/简介取数
        (("更名", "改名"),
         [(r"(\d{4})\s*年[^。；]{0,14}?更名为南京邮电大学(?!体育部|图书馆|学院)",
           "学校于{}年更名为南京邮电大学")], "full"),
        # 211/985 属性：资料未明确时，给出已知事实并如实说明（部分回答，不编造）
        (("211", "985"),
         [(r"(国家[“\"']?双一流[”\"']?建设高校)",
           "资料未明确说明南邮是否属于 211/985；已知南邮是{}")], "intro"),
        # 办学性质（公办/民办）：章程“学校性质”条款确定性取数
        (("公办", "民办"),
         [(r"学校性质[：:]\s*([^。\n]{2,20})", "办学性质：{}（公办）")], "full"),
        # 地址（全文回退）
        (("地址", "在哪", "位置"),
         [(r"([\u4e00-\u9fa5]{2,}(?:路|街|大道)\s*\d+\s*号)", "地址：{}")], "full"),
        # 咨询电话（优先“招生”页，再全文；必须紧跟“电话/联系电话”）
        (("电话", "联系方式"),
         [(r"(?:联系电话|咨询电话|招生电话|电\s*话)\s*[:：]?\s*"
           r"([（(]?0\d{2,3}[)）]?[-\s]?\d{7,8})", "咨询电话：{}")], "admission"),
    ]
    # REQ-24：一题多字段聚合——不再“命中即返回”，收集全部命中字段后合并输出
    results = []
    specific_campus = any(c in q for c in ("仙林校区", "三牌楼校区", "锁金村校区"))
    for kws, pats, scope in checks:
        if not any(k in q for k in kws):
            continue
        # 问具体校区时，不叠加通用“校区/地址”规则
        if specific_campus and kws in (("校区",), ("地址", "在哪", "位置")):
            continue
        # 守卫 1：具体校区地址分支只在问“地址/在哪”时生效（“仙林校区有几栋实验楼”不应答地址）
        if kws in (("仙林校区",), ("三牌楼校区",), ("锁金村校区",)):
            if not _ADDRESS_Q_RE.search(q) or _COUNT_Q_RE.search(q):
                continue
        # 守卫 1.5：通用地址分支必须是“问地址/位置”，排除“在哪里查/查看/公示/办理…”这类问办事入口
        if kws == ("地址", "在哪", "位置"):
            if re.search(r"(查|查看|查询|公示|公布|发布|下载|办理|申请|报名|预约|获取|领取|打印|"
                         r"缴费|上传|提交|填写|检索|搜索|看|找|选课|缴费|哪一?年|哪年|几几年|何时|"
                         r"什么时候)", q):
                continue
            if not re.search(r"(地址|在哪|哪里|哪儿|位置|怎么走|怎么去|位于|地点|门牌)", q):
                continue
        # 守卫 2：在校生分支不套用“教职工/教师/老师”问题（口径不同），也不套用招生/专业/计划类问题
        if "在校" in "".join(kws) or "学生" in "".join(kws) or "总人数" in kws:
            if any(k in q for k in ("教职工", "专任教师", "教师", "老师", "师资",
                                    "招生", "录取", "计划", "综合评价", "专业", "分数线")):
                continue
        if scope == "intro":
            body = text
        elif scope == "admission":
            body = _admission_text() or _full_text()
        else:
            body = _full_text()
        if not body:
            continue
        # 更名沿革句常被硬换行拆成“2005\n年\n4\n月…”，匹配前去掉换行
        if kws == ("更名", "改名"):
            body = re.sub(r"\s*\n\s*", "", body)
        # “几个校区，分别什么地址”→ 聚合全部校区地址（每校区取首个完整门牌地址）
        if kws == ("地址", "在哪", "位置") and ("校区" in q or "分别" in q):
            addrs = re.findall(r"(仙林|三牌楼|锁金村)校区地址[：:]\s*([^。\n]{4,40})", body)
            best = {}
            for n, a in addrs:
                a = re.split(r"\s*邮编", a)[0].strip()
                if not re.search(r"\d+\s*号", a):
                    continue  # 跳过无门牌号的截断变体
                if n not in best:
                    best[n] = a
            if best:
                results.append("；".join(f"{n}校区地址：{best[n]}"
                                         for n in ("仙林", "三牌楼", "锁金村") if n in best))
                continue
        for pat, fmt in pats:
            m = re.search(pat, body)
            if m:
                results.append(fmt.format(m.group(1)))
                break
    if not results:
        return None
    result = "；".join(dict.fromkeys(results))
    # 年度问题：学校简介/质量报告给的是当前值，注明未按年份细分
    if re.search(r"20\d{2}\s*年", q):
        result += "（语料未按年份细分，为当前公开数据）"
    return result


_REFUSAL_MARKS = ("暂无法回答", "无法回答", "未完整覆盖", "未提及", "资料不足",
                  "不涉及", "无法确定", "未找到", "没有相关")


def is_refusal_text(text):
    """判断是否为“纯拒答”：明确拒答话术；或“资料未提及X”仅复述问题；或剥掉保留话术后无实质内容。

    按“实质信息量”判定：只要正文里有条款号（第X条）、数字或制度名称等可核查信息，
    就不是拒答——避免把“资料未提及……但可参考……”误判后二次贴原文。
    """
    t = (text or "").strip()
    if not t:
        return True
    # “结论：资料未提及…”式自述拒答（P2-1）：结论句出现拒答措辞且全文无“但/可参考”转折
    m = re.match(r"^(结论|回答|答)\s*[：:]\s*([^\n。]{0,80})", t)
    if m and re.search(r"未提及|未收录|未找到|未给出|没有相关|无法确定|无法回答|资料不足", m.group(2)) \
            and not re.search(r"[但不过]|可参考|建议改问|可以改问|已查", t[:220]):
        return True
    t = re.sub(r"^结论\s*[：:]\s*", "", t)  # 剥掉“结论：”标签后再判开头话术
    # 拒答话术只在“开头/句末”出现才算（长答案里偶发一句“无法回答”不应整段判拒）
    if re.match(r"^(暂|很抱歉|抱歉|对不起)?[^。]{0,10}?无法回答", t):
        return True
    if re.search(r"[。！？]\s*(暂)?无法回答[。！？]?\s*$", t):
        return True
    # “资料未提及/未收录/未覆盖…”开头：若没有“但/可以推断/可参考”等转折，视为纯拒答
    if re.match(r"^(根据)?(现有)?(公开)?资料(中)?(未|没有)(提及|收录|覆盖|找到|相关)", t):
        if not re.search(r"[但不过]|可以推断|根据现有信息|可参考|参考", t):
            return True
    body = t
    for m in _REFUSAL_MARKS:
        body = body.replace(m, "")
    body = body.strip("，。；:：、 \n")
    # 含数字/条款号的短答案（如“专任教师2400余人”“第十条 有下列情况之一者…”）是有效答案
    if re.search(r"\d|第[一二三四五六七八九十百]+条", body):
        return False
    return len(body) < 12


_INSUFFICIENT_DECL_RE = re.compile(
    r"(?:资料(?:中)?(?:未|没有)(?:直接)?(?:收录|提及|覆盖|找到)|未直接收录|资料未覆盖|"
    r"资料不足|暂无(?:相关)?(?:统计|数据|记载))")
_INSUFFICIENT_ADVICE_RE = re.compile(
    r"(?:建议|可(?:以)?(?:向|到|通过|拨打|咨询|查看|登录|关注|联系)|以(?:学校)?官方|请以|为准)")


def is_insufficient_text(text: str) -> bool:
    """答案是否在告知“资料不足/未收录”（用于 insufficient 标记，不改变答案本身）。

    与 is_refusal_text 的区别：允许先给出一般性建议（答案优先），只要声明了资料缺口
    就应标记 insufficient=True，避免“未直接收录+建议查询”被误判成有据的完整答案。
    """
    t = (text or "").strip()
    if not t:
        return True
    if is_refusal_text(t):
        return True
    m = _INSUFFICIENT_DECL_RE.search(t)
    if not m:
        return False
    # 声明出现在结论区（前 120 字）即视为资料不足；出现在正文靠后时要求同时给出查询建议
    if m.start() < 120:
        return True
    return bool(_INSUFFICIENT_ADVICE_RE.search(t))


# 忠实度核查用的停用词（功能词/套话，不参与“是否有据”判断）
_STOP_TOKENS = set("""
的 了 是 在 有 和 与 及 或 吗 呢 啊 吧 我 你 他 它 这 那 就 也 都 很 会 能 将 对 从 到 为 以 上 下 中 个 位 名 两 一 二 三 四 五 六 七 八 九 十 百 千 万
根据 现有 公开 资料 暂 无法 回答 该 问题 可以 就是 以及 一个 两个 三个 这个 那个 我们 他们
现为 现任 目前 主要 一些 其中 同时 此外 因此 所以 综上 由此
""".split())


# 高风险事实：无据时必须拒答（防止编造学校属性/金额）
_HIGH_RISK = ("211", "985", "双一流", "排名", "金额", "学费", "分数线")


def faithfulness_verdict(answer, context, query):
    """软校验，返回 (ok, reason, high_risk)。

    - ok=True：可直接作答；
    - ok=False + high_risk=True：高风险事实无据 → 应拒答；
    - ok=False + high_risk=False：低置信 → 保留答案并标注（不拒答）。
    """
    a = answer or ""
    if ("暂无法回答" in a) or ("无法回答" in a) or ("超出本系统" in a):
        return True, "refusal", False
    ans_nums = set(re.findall(r"\d+", a))
    ctx_nums = set(re.findall(r"\d+", context or ""))
    num_missing = bool(ans_nums - ctx_nums)
    q_tokens = set(tokenize(query or ""))
    a_tokens = [t for t in tokenize(a)
                if t not in _STOP_TOKENS and t not in q_tokens and len(t) >= 2]
    if not a_tokens:
        return True, "ok", False
    ctx_tokens = set(tokenize(context or ""))
    hit = sum(1 for t in a_tokens if t in ctx_tokens)
    ratio = hit / len(a_tokens)
    low_overlap = (ratio < 0.3) and len(a_tokens) > 3
    high_risk = any(k in (query or "") for k in _HIGH_RISK)
    if num_missing:
        return False, "number_not_in_context", high_risk
    if low_overlap:
        return False, "low_overlap", high_risk
    return True, "ok", False


def faithfulness_check(answer, context, query):
    """兼容旧接口：True 表示有据/或为拒答。"""
    ok, _, _ = faithfulness_verdict(answer, context, query)
    return ok


# ---------------- 多轮对话辅助 ----------------
_REFER_WORDS = ("它", "它们", "这个", "那个", "该专业", "该学院", "该校", "该办法",
                "上述", "前面", "刚才", "还有", "那么", "这", "此专业", "此规定", "此事")
_FOLLOW_START_RE = re.compile(r"^(那|还有|另外|此外|同时|并且|而且|如果|那么|换|再|除此之外|请问那)")
# 跟踪/承接上一轮时不该单独作为检索锚点的泛词
_TOPIC_STOP = {"请问", "一下", "我想", "想了解", "了解", "知道", "需要", "可以", "能否", "是否",
               "如果", "那么", "这个", "那个", "我们", "学校", "南邮", "南京邮电大学", "多少",
               "什么", "怎么", "如何", "哪些", "哪里", "哪儿", "时候", "一般", "大概", "左右"}


# 口语/异称 → 语料用词（只用于检索与门控，展示仍用原问题）
_SYNONYMS = (
    ("宿舍费", "住宿费"),
    ("宿舍", "宿舍 住宿 "),
    ("咋", "怎么"),
    ("报名", "报名 招生 报考"),
)


# 口语别名 → 官方用词（与 retriever._ALIASES 保持一致；门控/意图与检索共用扩展结果）
_ALIAS_SYNONYMS = (
    ("保研", ("推免", "推荐免试")),
    ("综测", ("综合素质测评",)),
    ("大创", ("大学生创新创业训练计划",)),
)


def expand_query(query: str) -> str:
    """同义扩展：把口语/异称映射到语料里的说法。

    实测「宿舍费贵不贵」因“宿舍费”检索不到“住宿费”而被门控判为未收录；
    「保研政策/综测怎么算」检索能命中推免/综测文档，但门控按字面词判覆盖率会误拒（评审 P1-1），
    因此别名归一必须同时进入意图/门控用的扩展串。
    """
    q = query or ""
    for k, v in _SYNONYMS:
        if k in q and v not in q:
            q = q.replace(k, v)
    extra = []
    for a, words in _ALIAS_SYNONYMS:
        if a in q:
            for w in words:
                if w not in q and w not in extra:
                    extra.append(w)
    return (q + " " + " ".join(extra)).strip() if extra else q


def _topic_phrase(text, max_chars=48):
    """从上一问提取主题短语（用于追问改写）：主题词优先、去泛词、控制长度。"""
    t = (text or "").strip()
    if not t:
        return ""
    if len(t) <= 40:
        return t
    from .retriever import tokenize as _tk   # 延迟导入避免循环
    toks = [w for w in _tk(t) if len(w) >= 2 and w not in _TOPIC_STOP
            and w not in _STOP_TOKENS and not re.fullmatch(r"\d+", w)]
    seen, picks = set(), []
    for w in toks:
        if w in seen:
            continue
        seen.add(w)
        picks.append(w)
        if len(" ".join(picks)) >= max_chars:
            break
    return " ".join(picks).strip() or t[:max_chars]


def needs_history(query):
    """追问是否需要关联上一轮：含指代/衔接词、缺主题词；自包含的短问题不再强拼历史。"""
    q = (query or "").strip()
    if not q:
        return False
    if any(w in q for w in _REFER_WORDS) or _FOLLOW_START_RE.match(q):
        return True
    from .intent import has_topic
    has_own = has_topic(q) or bool(re.search(
        r"(学院|专业|校区|课程|考试|学费|宿舍|食堂|图书|奖学金|助学金|推免|保研|转专业|"
        r"学位|论文|就业|招生|导师|校园卡|校医院|校车|军训|体测|辅修|学籍|选课|毕业|"
        r"答辩|实习|户口|银行卡|水电|门诊|医保|邮箱|网络|作息|运动会|开题|盲审)", q))
    return not has_own


def rewrite_query(query, history):
    """追问改写（resolved query）：用于检索/意图/门控/结构化，回答仍按原问题展示。

    - 触发不再只看“长度≤12”：指代、衔接词开头、缺主题词的追问都关联上一轮；
    - 拼接的是上一问的“主题短语”（长问不整段复制），避免长追问把检索串稀释。
    """
    q = (query or "").strip()
    if not config.HISTORY_REWRITE or not history:
        return q
    last_q = ""
    for h in reversed(history):
        cand = (h.get("q") or "").strip()
        if cand:
            last_q = cand
            break
    if not last_q:
        return q
    if not needs_history(q):
        return q
    topic = _topic_phrase(last_q)
    if not topic:
        return q
    if q.startswith(topic):
        return q
    return f"{topic} {q}"


def _strip_citations(text):
    return re.sub(r"\[\d+\]", "", text or "").strip()


def _hist_answer_digest(answer: str, limit: int | None = None) -> str:
    """历史答案摘要：保留首句 + 含数字/条款号的句子（跨轮引用数字时不丢），总长受 limit 限制。"""
    a = _strip_citations(clean_answer(answer or ""))
    limit = limit or config.HISTORY_ANSWER_CHARS
    if len(a) <= limit:
        return a
    sents = [x for x in re.split(r"(?<=[。！？\n])", a) if x.strip()]
    if not sents:
        return a[:limit]
    out = sents[0].strip()
    for sx in sents[1:]:
        sx = sx.strip()
        if re.search(r"\d|第[一二三四五六七八九十百]+条", sx) and len(out) + len(sx) <= limit + 60:
            out += sx
    return out[:limit]


def _truncate_ctx(ctx: str, room: int) -> str:
    """按资料块边界截断上下文（避免把一个块切半），至少保留一块。"""
    if len(ctx) <= room:
        return ctx
    parts = ctx.split("\n\n[")
    if len(parts) <= 1:
        return ctx[:room]
    out, used = parts[0], len(parts[0])
    for p in parts[1:]:
        piece = "\n\n[" + p
        if used + len(piece) > room:
            break
        out += piece
        used += len(piece)
    return out if out else ctx[:room]


def build_messages(system, history, ctx, query):
    """组装多轮 messages：system + 历史 Q/A + 本轮参考资料 + 当前问题。

    预算顺序：system → 本轮问题 → 历史（保底最近 1 轮，上限约 28%）→ 参考资料。
    历史先占份额，避免长问题 + 长上下文把历史挤成 0 轮（review P1-3）。
    """
    system = system or ""
    query = query or ""
    ctx = ctx or ""
    # token 预算（字符近似：中文约 1.3 字/token）
    max_chars = min(config.MAX_PROMPT_CHARS,
                    int((config.LLM_N_CTX - config.LLM_MAX_TOKENS - 64) * 1.3))
    # 1) 历史优先（从新到旧），最多占 28% 预算；最近一轮尽量保底
    hist = list(history or [])[-config.MAX_HISTORY_TURNS:]
    hist_cap = int(max_chars * 0.25)
    picked, used = [], 0
    for h in reversed(hist):
        qh = (h.get("q") or "").strip()
        if len(qh) > 240:
            qh = qh[:240]
        ah = _hist_answer_digest(h.get("a") or "")
        cost = len(qh) + len(ah) + 16
        if used + cost <= hist_cap:
            picked.append((qh, ah))
            used += cost
        elif not picked and cost <= hist_cap * 1.6:
            # 最近一轮超一点也保留（截短答案）
            keep_q = qh[:160]
            keep_a = ah[:config.HISTORY_ANSWER_CHARS]
            picked.append((keep_q, keep_a))
            used += len(keep_q) + len(keep_a) + 16
        else:
            break
        if used >= hist_cap:
            break
    # 2) 剩余预算给本轮问题与参考资料（问题不截断，上下文按块裁）
    remain = max_chars - len(system) - len(query) - 24 - used
    if remain < 400:
        remain = 400
    if len(ctx) > remain:
        ctx = _truncate_ctx(ctx, remain)
    msgs = [{"role": "system", "content": system}]
    for qh, ah in reversed(picked):
        msgs.append({"role": "user", "content": qh})
        msgs.append({"role": "assistant", "content": ah})
    msgs.append({"role": "user", "content": f"【参考资料】\n{ctx}\n\n【问题】\n{query}"})
    return msgs


# 复合长问识别：跨 ≥2 个不同数据域时，结构化直答不能只抓一个字段就结束（评审 S2）
_DOMAIN_PATTERNS = (
    r"录取(?:最低|最高)?分|最低分|最高分|分数线|位次",
    r"课程设置|课程|培养方案|转专业|辅修|保研比例|推免比例|保研|推免",
    r"学费|住宿费|学杂费|收费标准|预收",
    r"食堂|宿舍条件|几人间|住宿条件|空调|热水|校历|作息",
    r"奖学金|助学金|助学贷款|资助标准",
    r"师资|专任教师|教授|院士",
)


def is_compound_question(text):
    """长问同时涉及 ≥2 个数据域（分数/课程/费用/生活/资助/师资）→ 不交给结构化单字段直答。"""
    q = text or ""
    if len(q) < 24:
        return False
    return sum(1 for p in _DOMAIN_PATTERNS if re.search(p, q)) >= 2


# 追问结构化重试用：从上一问抽取“实体槽位”（年份/省份/科类/层次），避免整句拼接引入其他域关键词
_PROVINCES = ("北京", "天津", "河北", "山西", "内蒙古", "辽宁", "吉林", "黑龙江", "上海", "江苏",
              "浙江", "安徽", "福建", "江西", "山东", "河南", "湖北", "湖南", "广东", "广西",
              "海南", "重庆", "四川", "贵州", "云南", "西藏", "陕西", "甘肃", "青海", "宁夏", "新疆")
_LEVEL_WORDS = ("物理+化学", "物理+不限", "历史+不限", "物理类", "历史类", "艺术类", "体育类",
                "物理", "历史", "工科", "理科", "文科", "本科", "硕士", "研究生", "博士",
                "非全日制", "中外合作", "综合评价", "地方专项", "国家专项")


def history_entities(prev_q):
    """从上一问抽取可复用的查询实体（年份/省份/科类/层次），供追问的结构化重试使用。"""
    t = prev_q or ""
    parts = re.findall(r"20\d{2}", t)
    parts += [p for p in _PROVINCES if p in t]
    parts += [w for w in _LEVEL_WORDS if w in t]
    return " ".join(dict.fromkeys(parts)).strip()


def query_variants(query: str, intent: str | None = None, max_variants: int = 3):
    """R4 规则多查询（不增加 LLM 调用）：政策题补“办法/实施细则/申请 评审”，人数题补“在校生”。

    返回去重后的查询列表（第 1 条恒为原查询）。
    """
    q = re.sub(r"\s+", " ", (query or "").strip())
    out = [q] if q else []

    def add(s: str):
        s = re.sub(r"\s+", " ", s).strip()
        if s and s not in out:
            out.append(s)

    # 口语别名 → 官方用词（保研/综测/大创 等），dense 与 BM25 同步受益
    _alias = (("保研", "推免 推荐免试"), ("综测", "综合素质测评"),
              ("大创", "大学生创新创业训练计划"))
    for a, f in _alias:
        if a in q:
            add(q.replace(a, f))
            break
    if intent == "policy":
        base = re.sub(r"(需要什么|有哪些|什么|的)?(条件|政策|要求|标准|流程|规定|办法|细则|申请)$",
                      "", q).strip()
        base = base or q
        add(f"{base} 管理办法 实施细则")
        add(f"{base} 申请 条件 评审")
    elif "人数" in q:
        add(q.replace("人数", "在校生 人数"))
        add(q.replace("人数", "学生 人数"))
    elif re.search(r"政策$", q):
        add(re.sub(r"政策$", "办法", q))
    return out[:max_variants]


def split_questions(text):
    """把一条消息拆成多个子问题（按换行/问号）。只有 ≥2 个才算多问题。"""
    t = (text or "").strip()
    if not t:
        return []
    parts = []
    for line in re.split(r"[\n\r]+", t):
        line = line.strip()
        if not line:
            continue
        for seg in re.split(r"(?<=[？?])\s*", line):
            seg = seg.strip()
            if len(seg) >= 4:
                parts.append(seg)
    return parts if len(parts) >= 2 else [t]


# 子问拆分用：含这些疑问诉求的短句才视为独立子问
_INTERROG_RE = re.compile(r"多少|几[个栋座册人项]?|什么|哪些|哪一|哪里|哪儿|谁|是否|吗|"
                          r"怎么|如何|有没有|是不是|几点|几月|哪年")
# 后句含指代（前三者/两院/前者…）时必须与前句合并，拆分后语义不完整（如分段计算题）
_ANAPHORA_RE = re.compile(r"(前三者|前两者|前二者|前者|后者|两院|三院|上述|该院|该校|它们)")


def split_sub_questions(text, max_subs=3):
    """多子问拆分：先按换行/问号拆；单句内按“，/；”拆出至少两个带疑问诉求的诉求句。

    - 开头的背景/导语（无疑问词）不单独成问，作为公共前缀补给各子问；
    - 无疑问词的后续片段并入前一个子问（不丢诉求）；
    - 超过 max_subs 时把多出的诉求合并进最后一个子问（不直接丢弃）。
    """
    t = (text or "").strip()
    if not t:
        return []
    base = split_questions(t)
    if len(base) >= 2:
        if any(_ANAPHORA_RE.search(s) for s in base[1:]):
            return [t]
        subs = [s for s in base if s.strip()]
        if len(subs) > max_subs:
            subs = subs[:max_subs - 1] + ["；".join(subs[max_subs - 1:])]
        return subs
    segs = [s.strip(" ，,；;") for s in re.split(r"[，,；;]", t) if s.strip(" ，,；;")]
    if len(segs) < 2:
        return [t]
    if any(_ANAPHORA_RE.search(s) for s in segs[1:]):
        return [t]
    if not all(len(s) >= 5 for s in segs) or sum(1 for s in segs if _INTERROG_RE.search(s)) < 2:
        return [t]
    lead = []
    while segs and not _INTERROG_RE.search(segs[0]):
        lead.append(segs.pop(0))
    if len(segs) < 2:
        return [t]
    subs = []
    for s in segs:
        if _INTERROG_RE.search(s) or not subs:
            subs.append(s)
        else:
            subs[-1] = subs[-1] + "，" + s
    prefix = "，".join(lead)
    if prefix:
        subs = [f"{prefix}，{s}" if i == 0 else s for i, s in enumerate(subs)]
    if len(subs) > max_subs:
        subs = subs[:max_subs - 1] + ["；".join(subs[max_subs - 1:])]
    return subs


def _prov_tail(title, note=""):
    """结构化答案的“口径/来源”尾注（回答详细度优化 P0-5）。"""
    bits = [b for b in (title, note) if b]
    return ("\n\n（口径：%s）" % "；".join(bits)) if bits else ""


class _RetrieverCompat:
    """``RAGService.retrieval`` 的只读兼容门面（旧脚本读取 ``pipe.retriever.size``）。"""

    def __init__(self, service):
        object.__setattr__(self, "_service", service)

    @property
    def size(self):
        try:
            _run_coro(self._service.retrieval.ensure_loaded())
        except Exception:  # noqa: BLE001
            pass
        return int(getattr(self._service.retrieval, "index_size", 0) or 0)


def _run_coro(coro):
    """同步代码里执行协程：无事件循环时 asyncio.run；已在循环内则放到临时线程。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    box: dict = {}

    def _runner():
        try:
            box["result"] = asyncio.run(coro)
        except BaseException as exc:  # noqa: BLE001
            box["error"] = exc

    t = threading.Thread(target=_runner, daemon=True)
    t.start()
    t.join()
    if "error" in box:
        raise box["error"]
    return box.get("result")


class RAGPipeline:
    """CLI / 脚本兼容门面：唯一业务实现是 ``app.services.rag_service.RAGService``（P2-4）。

    以前这里有一份与 Web 并行的检索→门控→生成实现；现在 ``answer()`` 直接委托
    ``RAGService.answer()``（流式则桥接 ``stream_events``），保证 CLI 自测与 Web
    同题结果一致。``retriever`` / ``llm`` 仅为 legacy 与旧脚本保留只读属性。
    """

    def __init__(self, retriever=None, llm=None):
        self._service = None

    @property
    def service(self):
        if self._service is None:
            # 延迟导入：src.rag 被 app.services.rag_service 导入，顶层 import 会循环
            from app.api.deps import get_rag_service
            self._service = get_rag_service()
        return self._service

    @property
    def retriever(self):
        return _RetrieverCompat(self.service)

    @retriever.setter
    def retriever(self, _value):
        # 旧 legacy/engine.py 重建索引后会直接赋值；索引热替换由 RetrievalService 负责
        pass

    @property
    def llm(self):
        return self.service.backend

    def retrieve(self, query, top_k=None):
        return _run_coro(self._retrieve_async(query, top_k))

    async def _retrieve_async(self, query, top_k=None):
        await self.service.retrieval.ensure_loaded()
        results, _conf = await self.service.retrieval.search_with_conf(query, top_k)
        return results

    def answer(self, query, top_k=None, stream=False, cancel_event=None,
               history=None, max_tokens=None):
        """对外入口（同步）：非流式委托 ``RAGService.answer``；``max_tokens`` 保留兼容不再生效。"""
        if stream:
            return self._stream_answer(query, top_k=top_k, history=history,
                                       cancel_event=cancel_event)
        res = _run_coro(self._answer_async(query, top_k=top_k, history=history))
        res.setdefault("top_score", 0.0)
        res.setdefault("extractive", False)
        return res

    async def _answer_async(self, query, top_k=None, history=None):
        return await self.service.answer(query, history=history, top_k=top_k)

    def _stream_answer(self, query, top_k=None, history=None, cancel_event=None):
        """把 ``RAGService.stream_events`` 桥接为同步生成器（legacy/engine.py 兼容）。"""
        import queue

        q: "queue.Queue" = queue.Queue()
        state = {"faithful": True, "final": None, "cancelled": False, "timeout": False}
        sources: list = []

        def _worker():
            async def _run():
                text: list[str] = []
                agen = self.service.stream_events(query, history=history, top_k=top_k)
                try:
                    async for ev in agen:
                        if cancel_event is not None and cancel_event.is_set():
                            state["cancelled"] = True
                            break
                        kind = ev.get("event")
                        if kind == "delta":
                            piece = ev.get("text") or ""
                            text.append(piece)
                            q.put(("chunk", piece))
                        elif kind == "sources":
                            sources.clear()
                            sources.extend(ev.get("sources") or [])
                        elif kind == "done":
                            state["faithful"] = bool(ev.get("faithful", True))
                            state["final"] = "".join(text)
                        elif kind == "error":
                            q.put(("error", ev.get("message") or "error"))
                finally:
                    try:
                        await agen.aclose()
                    except Exception:  # noqa: BLE001
                        pass
                state["final"] = "".join(text)
                q.put(("end", None))

            try:
                asyncio.run(_run())
            except Exception as exc:  # noqa: BLE001
                q.put(("error", str(exc)))
                q.put(("end", None))

        threading.Thread(target=_worker, daemon=True).start()

        def _gen():
            while True:
                kind, payload = q.get()
                if kind == "end":
                    break
                if kind == "chunk":
                    yield payload
                elif kind == "error":
                    raise RuntimeError(payload)

        return {"stream": _gen(), "sources": sources, "state": state,
                "insufficient": False, "top_score": 0.0, "intent": "unknown"}


_pipeline = None
_pipeline_lock = threading.Lock()


def dense_available():
    """兼容旧接口：当前检索服务是否启用稠密向量（未知/未加载返回 None）。"""
    try:
        from app.api.deps import get_retrieval_service
        return bool(get_retrieval_service().status().get("dense_ok"))
    except Exception:  # noqa: BLE001
        return None


def llm_available():
    """兼容旧接口：生成后端是否可用（由 LLMService.health 给出）。"""
    try:
        from app.api.deps import get_llm_service
        return bool(get_llm_service().health().get("backend"))
    except Exception:  # noqa: BLE001
        return None


def get_pipeline():
    """返回统一 pipeline 的同步兼容门面（内部委托 RAGService，按需惰性加载）。"""
    global _pipeline
    if _pipeline is None:
        with _pipeline_lock:
            if _pipeline is None:
                _pipeline = RAGPipeline()
    return _pipeline
