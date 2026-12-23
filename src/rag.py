# -*- coding: utf-8 -*-
"""RAG 流水线：检索 -> 组装带引用上下文 -> Qwen3 生成 -> 返回答案+来源。

- 保留数据来源（每块带 URL）；
- 正确处理“信息不足”：以原始稠密余弦相似度(绝对置信度)判低时不强答，避免幻觉；
- 两级降级兜底：稠密向量不可用 -> BM25；大模型不可用 -> 抽取式回答；
- 支持流式生成与引用标注。
"""
import os
import re
import threading
import time

import config

from .retriever import Retriever, tokenize
from .llm import get_llm, clean_answer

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
    "如果资料里没有相关信息，我会如实回答“暂无法回答”，不编造。"
)


def is_capability_query(query: str) -> bool:
    q = (query or "").strip()
    return any(p in q for p in _CAPABILITY_PATTERNS)

# 网页导航/功能样板行特征，抽取式回答时剔除
_BOILER_RE = re.compile(
    r"(首页|大图切换|分享至|上一篇|下一篇|最新文章|最热文章|相关文章|"
    r"返回顶部|版权所有|Copyright|浏览次数|发布时间|文章来源|热门标签|"
    r"更多>>|点击量|浏览量|文章来源|技术支持)")

SYSTEM_PROMPT = (
    "你是南京邮电大学校园信息问答助手。请依据【参考资料】回答，并严格按下面的三段式书写。\n"
    "全部使用纯文本：不要用 Markdown 标记（不要用井号、星号、短横线、竖线这类符号），列表统一用“· ”。\n"
    "\n"
    "第一段（结论）：一句话直接回答问题，20~60 字。有数字、名称、年份的，必须给准确。\n"
    "第二段（要点）：换行写“要点：”，再用 2~4 行“· ”列出依据，每行 15~40 字。\n"
    "  资料里有明确的出处、时间、范围时，请一并写清；资料没有的不要自己补。\n"
    "第三段（补充）：资料里还有紧密相关的内容时，写“补充：”加 1~2 句"
    "（相关条目、易混淆点、办理入口、版本差异）；没有就不写这一段。\n"
    "\n"
    "硬性要求：\n"
    "1. 只要【参考资料】里有相关信息，就必须基于资料作答，不要轻易拒答；\n"
    "2. 不要写“根据资料”“根据现有公开资料”“综上所述”“因此，答案是”这类套话，也不要复述问题；\n"
    "3. 资料只覆盖一部分时：把已知部分讲清楚，并用一句话说明哪一点资料里没有，"
    "不要用“资料未完整覆盖”代替回答；\n"
    "4. 资料中没有明确出现的事实（211/985、排名、金额、分数线、具体数字）一律不编造，可写“资料未提及”；\n"
    "5. 不要重复同一句话；总长度控制在 150~300 字，问题要求详细介绍时可到 500 字；\n"
    "6. 只有资料与问题完全无关时，才回答“暂无法回答该问题”。"
)

# 意图感知的提示词变体（在通用提示词后追加作答要求）
_INTENT_HINTS = {
    "factual": ("本题是事实题：先给准确结论，再补 1~3 条依据（含义、出处、时间、相关条目），"
                "总 150~250 字。不要只写一句话。"),
    "numeric": ("本题是数值题：先给“数字+单位+口径”（统计时间、统计范围、是否含附属机构），"
                "再补 2~3 条相关数据或说明，最后点明出处；总 120~220 字。不要只回一个数字。"),
    "list": ("本题是列举题：先给总数（如“共 X 项”），再逐项写“名称：一句话说明”，"
             "不要只堆名词；总 200~350 字。资料不全时说明缺哪一项。"),
    "overview": ("本题是概述题：分 3~5 点写（办学定位、历史沿革、办学规模、学科特色、校区分布），"
                 "每点 1~2 句，总 250~450 字。"),
    "table": ("本题是查表题：先给数值，再说明表名与口径（省份、批次、专业、年份、单位），"
              "并给同表 1~2 条相邻数据作参照；总 120~250 字。"),
    "calc": ("本题是计算题：先给结果（含单位），再在“要点”里逐条写算式（每一步单独一行）"
             "与口径（费率出处、适用年度、假设条件），补充里写其他类别费率或“多退少补”等注意事项；"
             "总 150~300 字。"),
    "oos": "本题超出资料范围：用 1~2 句说明能回答的校园主题范围即可。",
}


_FACTUAL_FEWSHOT = (
    "\n示例：\n问：南邮校训是什么？\n"
    "答：结论：南京邮电大学校训是“厚德、弘毅、求是、笃行”八个字。\n"
    "要点：\n"
    "· 厚德：出自《易经·坤卦》，意为增厚美德、容载万物。\n"
    "· 弘毅：出自《论语·泰伯》，指心胸宽广、意志坚强。\n"
    "补充：校风为“勤奋、求实、进取、创新”，南邮精神为“信达天下 自强不息”。"
)


def prompt_for(intent):
    base = SYSTEM_PROMPT
    hint = _INTENT_HINTS.get(intent)
    text = base + ("\n" + hint if hint else "")
    if intent == "factual":
        text += _FACTUAL_FEWSHOT
    return text


def _norm_url(u):
    """URL 归一化：统一 http/https、去掉末尾斜杠，用于来源去重。"""
    return (u or "").strip().replace("https://", "http://").rstrip("/")


def build_context(results):
    """把检索结果组装成带编号的上下文。

    - **上下文保留全部分块**（同一页面的多个块都要送给模型，否则会漏掉关键句）；
    - **来源表按 URL 去重**（避免同一页面在引用里重复显示）。
    """
    lines = []
    sources = []
    seen_urls = set()
    for i, (doc, score) in enumerate(results, start=1):
        title = doc.get("title") or doc.get("url", "")
        lines.append(f"[{i}]（来源：{title}）\n{doc['text']}")
        key = _norm_url(doc.get("url", ""))
        if key in seen_urls:
            continue
        seen_urls.add(key)
        sources.append({"id": len(sources) + 1, "title": title,
                        "url": doc.get("url", ""),
                        "local_path": doc.get("local_path", ""),
                        "is_file": doc.get("is_file", False),
                        "score": round(score, 4),
                        "category": doc.get("category", "")})
    return "\n\n".join(lines), sources


# 新闻/活动类句子（抽取兜底时避开，避免把“南邮举行…”当答案）
_NEWS_RE = re.compile(r"(举行|举办|召开|圆满|开幕|落幕|调研|走访|来访|讲座|报告会|座谈会|"
                      r"慰问|看望|莅临|出席|荣获|喜获|表彰|颁奖)")


def extract_sentences(query, text, max_len=400):
    """从资料原文中抽取与问题最相关的句子，并剔除网页导航/标题样板，供降级回答使用。"""
    # 泛词（学校名/“学校”等）与虚词不参与重叠计算，避免任何句子都“沾边”
    q_terms = set(tokenize(query)) - _GENERIC_TERMS - _QUERY_STOP
    is_count = bool(re.search(r"几个|多少|几人|几种|几座|几栋|几间|几层", query))
    parts = re.split(r"(?<=[。！？；])|\n", text or "")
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
        overlap = sum(1 for t in tokenize(p) if t in q_terms)
        if overlap <= 0:
            continue  # 与问题毫无交集的句子不作为答案（避免“答非所问”）
        scored.append((overlap, p))
    if not scored:
        return ""
    # 只取“最高重叠”的句子；数量类问题优先含数字的句子
    if is_count:
        scored.sort(key=lambda x: (x[0] + (0.5 if re.search(r"\d|[一二三四五六七八九十]", x[1]) else 0)),
                    reverse=True)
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


def relevance_gate(query, results, min_coverage=0.6, min_matched=3):
    """相关性门控：dense 绝对分数对中文长句几乎没有区分度（无关问题也可达 0.68），
    因此改用「核心词在候选块中的覆盖率」判断资料是否覆盖该问题。

    用子串匹配而非分词精确匹配：jieba 对长问题会切出“学科专业”这类复合词，
    而资料里可能是“学科/专业”两段，精确匹配会误判为未覆盖。
    长问题天然含更多修饰词，覆盖率会被稀释，故补一条绝对命中数兜底。
    """
    terms = [t for t in core_terms(query) if t not in _GATE_STOP]
    if not terms:
        return {"ok": True, "coverage": 1.0, "terms": [], "matched": []}
    pool = " ".join((doc.get("text") or "") for doc, _score in (results or []))
    matched = [t for t in terms if t in pool]
    cov = len(matched) / len(terms)
    ok = cov >= min_coverage or len(matched) >= min_matched
    return {"ok": ok, "coverage": round(cov, 2),
            "terms": terms, "matched": matched}


def numeric_extract(query, context, max_len=90):
    """数值题确定性抽取：只返回“主题词紧跟数字”的精确片段。

    例：专任教师2400余人、本科招生专业52个、三个校区。
    长词优先、要求数字紧跟主题词，避免把“教师中有…1人”“2026年新闻”当答案。
    """
    q_terms = [t for t in tokenize(query)
               if t not in _STOP_TOKENS and t not in _GENERIC_TERMS and len(t) >= 2]
    if not q_terms:
        return None
    terms = sorted(set(q_terms), key=len, reverse=True)  # 长词优先
    for sent in re.split(r"(?<=[。！？；])|\n", context or ""):
        sent = sent.strip()
        if len(sent) < 5 or _BOILER_RE.search(sent):
            continue
        for t in terms:
            m = re.search(
                re.escape(t) + r"\s*[:：]?\s*(\d[\d,.]*)\s*(余|多)?\s*"
                r"(万余册|余万册|万册|万余|余万|万|册|个|人|名|年|元|平方米|门|项|台|套|间)?",
                sent)
            if m:
                return (t + m.group(1) + (m.group(2) or "") + (m.group(3) or ""))[:max_len]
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
                          r"教学楼|医院|打印|洗衣|饮水|健身|游泳|球场|操场)")


def school_fact(query):
    """学校级指标确定性抽取：从学校简介/质量报告正文正则取数（不依赖检索排序）。

    内置口语同义词（老师→专任教师、招多少个专业→招生专业、地址/电话 等），
    避免"有多少老师"这类问法因关键词不匹配而回退抓新闻。
    注意：**具体学院/单位的问题不套用学校级数字**（如"计算机学院教师人数"）。
    """
    if not query:
        return None
    q = query
    # 具体学院/单位（计算机学院、通信学院、教务处、图书馆…）→ 不用学校整体数据
    if _COLLEGE_RE.search(q) and not re.search(r"全校|学校整体|学校共有|学校现有", q):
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
        (("在校学生", "在校生", "全日制在校", "多少学生", "学生人数"),
         [(r"全日制在校生总人数为\s*(\d[\d,]*)\s*人", "全日制在校生总人数约{}人"),
          (r"在校学生\s*([\d.]+)\s*万余?人", "全日制在校学生约{}万余人")], "intro"),
        # 指定校区地址（问“三牌楼校区在哪儿”）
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
        # 211/985 属性：资料未明确时，给出已知事实并如实说明（部分回答，不编造）
        (("211", "985"),
         [(r"(国家[“\"']?双一流[”\"']?建设高校)",
           "资料未明确说明南邮是否属于 211/985；已知南邮是{}")], "intro"),
        # 地址（全文回退）
        (("地址", "在哪", "位置"),
         [(r"([\u4e00-\u9fa5]{2,}(?:路|街|大道)\s*\d+\s*号)", "地址：{}")], "full"),
        # 咨询电话（优先“招生”页，再全文；必须紧跟“电话/联系电话”）
        (("电话", "联系方式"),
         [(r"(?:联系电话|咨询电话|招生电话|电\s*话)\s*[:：]?\s*"
           r"([（(]?0\d{2,3}[)）]?[-\s]?\d{7,8})", "咨询电话：{}")], "admission"),
    ]
    for kws, pats, scope in checks:
        if not any(k in q for k in kws):
            continue
        if scope == "intro":
            body = text
        elif scope == "admission":
            body = _admission_text() or _full_text()
        else:
            body = _full_text()
        if not body:
            continue
        for pat, fmt in pats:
            m = re.search(pat, body)
            if m:
                result = fmt.format(m.group(1))
                # 年度问题：学校简介/质量报告给的是当前值，注明未按年份细分
                if re.search(r"20\d{2}\s*年", q):
                    result += "（语料未按年份细分，为当前公开数据）"
                return result
    return None


_REFUSAL_MARKS = ("暂无法回答", "无法回答", "未完整覆盖", "未提及", "资料不足",
                  "不涉及", "无法确定", "未找到", "没有相关")


def is_refusal_text(text):
    """判断是否为“纯拒答”：明确拒答话术；或“资料未提及X”仅复述问题；或剥掉保留话术后无实质内容。"""
    t = (text or "").strip()
    if not t:
        return True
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
    # 含数字的短答案（如“专任教师2400余人”）是有效答案，不算拒答
    if re.search(r"\d", body):
        return False
    return len(body) < 12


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
_REFER_WORDS = ("它", "他", "她", "这个", "那个", "该", "上述", "前面", "刚才",
                "还有", "那么", "那", "呢", "这", "此")


# 口语/异称 → 语料用词（只用于检索与门控，展示仍用原问题）
_SYNONYMS = (
    ("宿舍费", "住宿费"),
    ("宿舍", "宿舍 住宿"),
    ("咋", "怎么"),
    ("报名", "报名 招生 报考"),
)


def expand_query(query: str) -> str:
    """同义扩展：把口语/异称映射到语料里的说法。

    实测「宿舍费贵不贵」因“宿舍费”检索不到“住宿费”而被门控判为未收录。
    """
    q = query or ""
    for k, v in _SYNONYMS:
        if k in q and v not in q:
            q = q.replace(k, v)
    return q


def rewrite_query(query, history):
    """追问改写：短问/含指代时拼上一问（仅用于检索，回答仍用原问题）。"""
    q = (query or "").strip()
    if not config.HISTORY_REWRITE or not history:
        return q
    last_q = (history[-1].get("q") or "").strip()
    if not last_q:
        return q
    if len(q) <= 12 or any(w in q for w in _REFER_WORDS):
        return f"{last_q} {q}"
    return q


def _strip_citations(text):
    return re.sub(r"\[\d+\]", "", text or "").strip()


def build_messages(system, history, ctx, query):
    """组装多轮 messages：system + 历史 Q/A + 本轮参考资料 + 当前问题。

    - 历史答案剥离 [n]、截断到 HISTORY_ANSWER_CHARS；
    - 历史轮次不带参考资料；
    - 从新到旧累加，超过预算即停止加入更旧历史；
    - token 预算兜底：chars/1.3 估算，保证 prompt + max_tokens <= n_ctx - 64。
    """
    system = system or ""
    query = query or ""
    ctx = ctx or ""
    # token 预算（字符近似：中文约 1.3 字/token）
    max_chars = min(config.MAX_PROMPT_CHARS,
                    int((config.LLM_N_CTX - config.LLM_MAX_TOKENS - 64) * 1.3))
    room = max_chars - len(system) - len(query) - 24
    if room < 400:                      # 预算过紧时至少保留一点资料
        room = 400
    if len(ctx) > room:
        ctx = ctx[:room]
    msgs = [{"role": "system", "content": system}]
    base = len(system) + len(ctx) + len(query) + 24
    budget = max(0, max_chars - base)
    hist = list(history or [])[-config.MAX_HISTORY_TURNS:]
    picked, used = [], 0
    for h in reversed(hist):
        q = (h.get("q") or "").strip()
        a = _strip_citations(clean_answer(h.get("a") or ""))[:config.HISTORY_ANSWER_CHARS]
        cost = len(q) + len(a) + 16
        if used + cost > budget:
            break
        picked.append((q, a))
        used += cost
    for q, a in reversed(picked):
        msgs.append({"role": "user", "content": q})
        msgs.append({"role": "assistant", "content": a})
    msgs.append({"role": "user", "content": f"【参考资料】\n{ctx}\n\n【问题】\n{query}"})
    return msgs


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


def _prov_tail(title, note=""):
    """结构化答案的“口径/来源”尾注（回答详细度优化 P0-5）。"""
    bits = [b for b in (title, note) if b]
    return ("\n\n（口径：%s）" % "；".join(bits)) if bits else ""


class RAGPipeline:
    def __init__(self, retriever=None, llm=_UNSET):
        self.retriever = retriever or Retriever()
        self.llm = get_llm() if llm is _UNSET else llm

    def retrieve(self, query, top_k=None):
        return self.retriever.search(query, top_k)

    def answer(self, query, top_k=None, stream=False, cancel_event=None,
               history=None, max_tokens=None):
        """对外入口：自动拆分"多问题一条消息"，逐个作答后合并。"""
        subs = split_questions(query)
        if len(subs) < 2:
            return self._answer_single(query, top_k, stream, cancel_event, history, max_tokens)
        results = [self._answer_single(s, top_k, False, cancel_event, history, max_tokens)
                   for s in subs]
        parts, sources, insuf = [], [], False
        for i, (s, r) in enumerate(zip(subs, results), 1):
            parts.append(f"{i}. {s}\n   {r.get('answer', '')}")
            sources.extend(r.get("sources") or [])
            if r.get("insufficient"):
                insuf = True
        combined = "\n\n".join(parts)
        if stream:
            state = {"faithful": True, "final": combined,
                     "cancelled": False, "timeout": False}
            def gen():
                yield combined
            return {"stream": gen(), "sources": sources, "insufficient": insuf,
                    "top_score": 1.0, "state": state}
        return {"answer": combined, "sources": sources,
                "insufficient": insuf, "top_score": 1.0}

    def _answer_single(self, query, top_k=None, stream=False, cancel_event=None,
                       history=None, max_tokens=None):
        """单问题作答（内部使用）。返回 dict: {answer, sources, insufficient, top_score, ...}。

        history: 多轮历史 [{"q":..., "a":...}, ...]（旧→新）。仅用于检索改写与 messages 组装，
        不参与忠实度核查。
        """
        # 元问题（如“你能做什么”）直接作答，不走检索/生成
        if is_capability_query(query):
            return {"answer": CAPABILITY_ANSWER, "sources": [],
                    "insufficient": False, "top_score": 1.0}
        # 结构化表格优先（录取人数/最低分等数值题）：确定性查表，保证数字准确
        try:
            from .structured import (table_lookup, table_sum, table_total, table_list,
                                     plan_sum, fee_calc, area_share, teacher_ratio,
                                     format_lookup, format_sum, format_total, format_list,
                                     format_plan, format_fee, format_area, format_teacher,
                                     source_url)
            # 学校级指标（老师人数/招生专业/校区/地址/电话/在校生）：确定性取数
            sf = school_fact(query)
            if sf:
                if any(k in query for k in ("电话", "地址", "联系方式")):
                    src_url, src_title = "https://zs.njupt.edu.cn/", "本科招生网"
                else:
                    src_url, src_title = "http://www.njupt.edu.cn/17220/list.htm", "学校简介"
                return {"answer": sf + _prov_tail(src_title, "数据截至该页面发布时"),
                        "sources": [{"id": 1, "title": src_title, "url": src_url,
                                     "score": 1.0, "category": "学校概况"}],
                        "insufficient": False, "top_score": 1.0, "structured": True}
            hit = table_lookup(query)
            if hit:
                return {"answer": format_lookup(hit) + _prov_tail(f"录取分数统计表（{hit['sheet']}）", "按省份/批次/专业统计"),
                        "sources": [{"id": 1, "title": f"录取分数统计（{hit['sheet']}）",
                                     "url": source_url(hit["source"]), "score": 1.0,
                                     "category": "招生数据"}],
                        "insufficient": False, "top_score": 1.0, "structured": True}
            hs = table_sum(query)
            if hs:
                return {"answer": format_sum(hs) + _prov_tail(f"招生计划表（{hs['sheet']}）", "按专业统计"),
                        "sources": [{"id": 1, "title": f"招生计划（{hs['sheet']}）",
                                     "url": source_url(hs["source"]), "score": 1.0,
                                     "category": "招生数据"}],
                        "insufficient": False, "top_score": 1.0, "structured": True}
            ht2 = table_total(query)
            if ht2:
                return {"answer": format_total(ht2) + _prov_tail("各专业录取分数统计表", "按 30 个省份汇总"),
                        "sources": [{"id": 1, "title": "各专业录取分数统计",
                                     "url": source_url(ht2.get("source", "")),
                                     "score": 1.0, "category": "招生数据"}],
                        "insufficient": False, "top_score": 1.0, "structured": True}
            hl = table_list(query)
            if hl:
                return {"answer": format_list(hl) + _prov_tail(f"录取分数统计表（{hl['sheet']}）", "按专业列出最低分/人数"),
                        "sources": [{"id": 1, "title": f"录取分数统计（{hl['sheet']}）",
                                     "url": source_url(hl.get("source", "")),
                                     "score": 1.0, "category": "招生数据"}],
                        "insufficient": False, "top_score": 1.0, "structured": True}
            hp = plan_sum(query)
            if hp:
                return {"answer": format_plan(hp) + _prov_tail("2026 年综合评价招生简章", "按首选/再选科目筛选"),
                        "sources": [{"id": 1, "title": "南京邮电大学2026年综合评价招生简章",
                                     "url": "https://zs.njupt.edu.cn/_t151/2026/0428/c2585a301108/page.htm",
                                     "score": 1.0, "category": "招生"}],
                        "insufficient": False, "top_score": 1.0, "structured": True}
            hf = fee_calc(query)
            if hf:
                return {"answer": format_fee(hf) + _prov_tail("2026 年普通本科招生章程", "按四年标准不变估算"),
                        "sources": [{"id": 1, "title": "南京邮电大学2026年普通本科招生章程",
                                     "url": "https://zs.njupt.edu.cn/2562/list.htm",
                                     "score": 1.0, "category": "招生"}],
                        "insufficient": False, "top_score": 1.0, "structured": True}
            ha = area_share(query)
            if ha:
                return {"answer": format_area(ha) + _prov_tail("2023-2024 学年本科教学质量报告 表3-2", "面积口径见原表"),
                        "sources": [{"id": 1, "title": "2023-2024学年本科教学质量报告 表3-2",
                                     "url": "https://jwc.njupt.edu.cn/", "score": 1.0,
                                     "category": "本科教学"}],
                        "insufficient": False, "top_score": 1.0, "structured": True}
            ht = teacher_ratio(query)
            if ht:
                return {"answer": format_teacher(ht) + _prov_tail("2023-2024 学年本科教学质量报告", "按专任/外聘/折合教师计算"),
                        "sources": [{"id": 1, "title": "2023-2024学年本科教学质量报告",
                                     "url": "https://jwc.njupt.edu.cn/", "score": 1.0,
                                     "category": "本科教学"}],
                        "insufficient": False, "top_score": 1.0, "structured": True}
        except Exception:
            pass
        from .intent import classify_intent, classify_intent_mode
        # 意图路由：默认规则优先、LLM 兜底（config.INTENT_MODE 可切 llm/rule）
        intent = (classify_intent_mode(query, self.llm)
                  if self.llm is not None else classify_intent(query))
        if intent == "oos":
            return {"answer": "该问题超出本系统的资料范围。", "sources": [],
                    "insufficient": True, "top_score": 0.0, "intent": intent}

        # 追问改写：短问/指代时拼上一问，仅用于检索（回答仍用原问题）
        retrieval_query = rewrite_query(query, history)
        results = self.retrieve(retrieval_query, top_k)
        # 以原始稠密余弦相似度判断“信息不足”；若词向量不可用则退化为 BM25 原始分
        conf = self.retriever.raw_confidence(retrieval_query)
        if conf.get("dense_enabled", False):
            low = conf["dense"] < config.SCORE_THRESHOLD
            conf_score = conf["dense"]
        else:
            low = conf["bm25"] < config.BM25_MIN_THRESHOLD
            conf_score = conf["bm25"]
        if not results or low:
            return {
                "answer": "暂无法回答该问题。",
                "sources": [],
                "insufficient": True,
                "top_score": conf_score,
                "intent": intent,
            }

        ctx, sources = build_context(results)
        system = prompt_for(intent)

        # 数值题：优先确定性抽取（学校简介正则 / 主题词+数字），比让 0.6B 猜更可靠
        if intent == "numeric":
            sf = school_fact(query)
            if sf:
                return {"answer": sf + _prov_tail("南京邮电大学学校简介", "数据截至该页面发布时"),
                        "sources": sources,
                        "insufficient": False, "top_score": conf_score,
                        "intent": intent, "extractive": True}
            ne = numeric_extract(query, ctx)
            if ne:
                return {"answer": ne, "sources": sources,
                        "insufficient": False, "top_score": conf_score,
                        "intent": intent, "extractive": True}

        # 大模型不可用时的兜底：抽取最相关段落（剔除网页导航样板）
        if self.llm is None:
            doc = results[0][0]
            snippet = extract_sentences(query, doc.get("text") or "")
            return {
                "answer": "（本地大模型不可用，已从资料中抽取最相关段落）\n" + snippet,
                "sources": sources, "insufficient": False,
                "top_score": conf_score, "extractive": True, "intent": intent,
            }

        messages = build_messages(system, history, ctx, query)
        refusal = "暂无法回答该问题。"

        def _soft_finalize(final):
            """软校验：高风险无据才拒答；低置信用标注；模型拒答/无数字时抽取兜底。"""
            ok, reason, high_risk = faithfulness_verdict(final, ctx, query)
            if not ok and high_risk:
                return refusal, False
            if not ok and not high_risk:
                note = "（注：该结论未在资料中直接给出，请以原文为准）"
                return (final + note) if final else final, True
            refused = is_refusal_text(final)
            if intent == "numeric" and (refused or reason == "number_not_in_context"
                                        or not re.search(r"\d", final or "")):
                ne = numeric_extract(query, ctx)
                if ne:
                    return ne, True
            if refused:
                doc = results[0][0]
                # 1) 先在检索结果（前 3 篇）里找相关原文
                combined = "\n".join((d.get("text") or "") for d, _ in results[:3])
                snippet = extract_sentences(query, combined)
                src_doc = doc
                # 2) 仍没有 → 全文兜底（数据可能在被遗漏的页面）
                if not (snippet and len(snippet) >= 8) and intent in ("factual", "numeric", "list", "table"):
                    ft_snippet = extract_sentences(query, _full_text())
                    if ft_snippet and len(ft_snippet) >= 8:
                        snippet = ft_snippet
                        src_doc = {"title": "南京邮电大学公开网站", "url": "", "is_file": False}
                ref = source_ref(src_doc)
                title = src_doc.get("title") or ""
                tail = f"\n（来源：{title}｜{ref}）" if ref else (f"\n（来源：{title}）" if title else "")
                if snippet and len(snippet) >= 8:
                    return "资料未直接给出结论，以下为相关原文：\n" + snippet + tail, True
                # 没有可用正文：给“未收录 + 来源指路”，而不是丢回一串页面标题
                head = "资料中未收录与该问题直接相关的正文"
                return (head + tail) if tail else head, True
            return final, True

        if stream:
            # 流式：边流边累计；支持超时/取消；结束后做软校验
            state = {"faithful": True, "final": None,
                     "cancelled": False, "timeout": False}
            def gen():
                buf = []
                start = time.time()
                inner = self.llm.generate_messages(messages, stream=True, max_tokens=max_tokens)
                try:
                    for piece in inner:
                        if cancel_event is not None and cancel_event.is_set():
                            state["cancelled"] = True
                            break
                        if time.time() - start > config.LLM_TIMEOUT:
                            state["timeout"] = True
                            break
                        buf.append(piece)
                        yield piece
                finally:
                    # 关键：取消/提前结束时立即关闭底层生成器，
                    # 释放 llama 上下文，避免下一条请求与之并发导致回答被截断
                    try:
                        inner.close()
                    except Exception:
                        pass
                final = clean_answer("".join(buf))
                if state["timeout"]:
                    final = (final + "（已超时，停止生成）") if final else "（生成超时，请稍后重试或换个问法）"
                streamed = final
                final2, ok = _soft_finalize(final)
                # 流式禁止“变短替换”：已输出的内容不能被更短的文本覆盖，只能追加
                if len(final2) >= len(streamed):
                    final = final2
                elif final2 and final2 not in streamed:
                    final = streamed + "\n\n" + final2
                state["faithful"] = ok
                state["final"] = final
            return {"stream": gen(), "sources": sources, "insufficient": False,
                    "top_score": conf_score, "state": state, "intent": intent}

        answer = clean_answer(self.llm.generate_messages(messages, max_tokens=max_tokens))
        answer, ok = _soft_finalize(answer)
        return {"answer": answer, "sources": sources,
                "insufficient": ("暂无法回答" in answer),
                "top_score": conf_score, "intent": intent}


_pipeline = None
_pipeline_lock = threading.Lock()
_dense_available = None   # None=未知, True/False=已判定
_llm_available = None     # None=未知, True/False=已判定


def dense_available():
    return _dense_available


def llm_available():
    return _llm_available


def get_pipeline():
    """构建并缓存 RAG 流水线（线程安全）。

    两级降级，确保真机环境“提问-回答”始终可用：
    - 词向量(torch)加载失败 -> 自动用纯 BM25 检索（只依赖 numpy/jieba）；
    - 大模型(llama_cpp)加载失败 -> 自动用抽取式回答（最相关资料原文 + 来源）。
    任何一路失败都不再抛异常阻断，而是带标注地降级。
    """
    global _pipeline, _dense_available, _llm_available
    if _pipeline is None:
        with _pipeline_lock:
            if _pipeline is None:
                import sys

                # 1) 词向量：失败则降级为 BM25
                emb = None
                try:
                    from .embedding import get_embedder
                    emb = get_embedder()
                    emb.load()
                    _dense_available = True
                except Exception as e:
                    print(f"[rag][warn] 词向量不可用，降级为 BM25 检索：{e}", file=sys.stderr)
                    emb = None
                    _dense_available = False

                ret = Retriever()
                if not ret.load(embedder=emb):
                    raise RuntimeError("尚未构建索引，请先在“数据采集”页采集并构建索引。")

                # 2) 大模型：失败则降级为抽取式回答
                llm = None
                try:
                    llm = get_llm()
                    llm.load()
                    _llm_available = True
                except Exception as e:
                    print(f"[rag][warn] 本地大模型不可用，降级为抽取式回答：{e}", file=sys.stderr)
                    llm = None
                    _llm_available = False

                _pipeline = RAGPipeline(ret, llm)
    return _pipeline
