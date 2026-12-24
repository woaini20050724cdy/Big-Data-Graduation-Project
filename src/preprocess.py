# -*- coding: utf-8 -*-
"""数据预处理：读取爬取结果，清洗、分块、生成文档清单(JSONL)。

输入: data/raw/manifest.jsonl + data/raw/pages|files/*.txt
输出: data/processed/docs.jsonl  每行一个 chunk:
    {id, url, title, category, text, chunk_index, crawled_at}
"""
import os
import re
import json
import hashlib
from urllib.parse import urlparse

import config


def split_paragraphs(text: str):
    """按换行与中文句末标点切分为段落/句子。"""
    text = re.sub(r"\n{2,}", "\n", text)
    parts = re.split(r"(?<=[。！？；])|\n", text)
    out = []
    for p in parts:
        p = re.sub(r"[ \t\u3000]+", " ", p).strip()
        if p:
            out.append(p)
    return out


def chunk_text(text: str, chunk_size=None, overlap=None):
    """贪心分块：段落累加至 chunk_size 字符，相邻块重叠 overlap 字符。"""
    chunk_size = chunk_size or config.CHUNK_SIZE
    overlap = overlap if overlap is not None else config.CHUNK_OVERLAP
    paras = split_paragraphs(text)
    chunks = []
    buf = ""
    for p in paras:
        if len(buf) + len(p) + 1 <= chunk_size:
            buf = f"{buf}\n{p}" if buf else p
        else:
            if buf:
                chunks.append(buf)
            # 超长段落单独切
            while len(p) > chunk_size:
                chunks.append(p[:chunk_size])
                p = p[chunk_size - overlap:]
            buf = p
    if buf:
        chunks.append(buf)
    return [c.strip() for c in chunks if c.strip()]


# ---------------- D3：政策文档条款级切分（clause-aware chunking） ----------------
_CLAUSE_RE = re.compile(r"第\s*([一二三四五六七八九十百零〇\d]+)\s*条")
_POLICY_TITLE_RE = re.compile(
    r"(办法|规定|细则|规则|章程|制度|手册|规范|实施意见|暂行规定|管理规定|"
    r"评审|评选|认定|测评|管理办法|条例|通知)")
_NOTICE_TITLE_RE = re.compile(r"(公示|名单|拟获得|拟推荐|拟表彰|获奖|录取名单|评选结果)")
_POLICY_CHUNK_MAX = 760          # 条款级合并上限（字符）
_DATE_LINE_RE = re.compile(r"20\d{2}\s*[-年./]\s*\d{1,2}\s*[-月./]?\s*\d{0,2}")


def classify_doc_type(title: str, text: str) -> str:
    """文档类型：policy（制度正文）/ notice_list（公示名单）/ list_page（栏目列表）/ detail。"""
    t = (title or "")
    body = text or ""
    if _NOTICE_TITLE_RE.search(t) and len(_CLAUSE_RE.findall(body)) <= 2:
        return "notice_list"
    clauses = len(_CLAUSE_RE.findall(body))
    has_sections = bool(re.search(r"(?:^|\n)[一二三四五六七八九十]+、", body))
    if _POLICY_TITLE_RE.search(t) and (clauses >= 2 or (len(body) >= 800 and has_sections)):
        return "policy"
    if clauses >= 4 and len(body) >= 600:
        return "policy"
    lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
    if len(lines) >= 12:
        dated = sum(1 for ln in lines if _DATE_LINE_RE.search(ln))
        avg = sum(len(ln) for ln in lines) / max(1, len(lines))
        if dated / len(lines) >= 0.3 and avg <= 26:
            return "list_page"
    return "detail"


def _extract_meta(title: str, text: str) -> dict:
    """制度元数据：生效/修订日期、发文号（都来自标题/正文，不臆造）。"""
    t = title or ""
    head = (text or "")[:800]
    eff = ""
    m = re.search(r"(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})?\s*日?(?:修订|施行|发布|印发)?", t)
    if m:
        eff = f"{m.group(1)}-{int(m.group(2)):02d}" + (f"-{int(m.group(3)):02d}" if m.group(3) else "")
    if not eff:
        m = re.search(r"自\s*(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*起\s*(?:施行|执行)",
                      head)
        if m:
            eff = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    doc_no = ""
    m = re.search(r"((?:校|教|学|发|院|苏)[\u4e00-\u9fff]{0,4}[〔【\[]\s*20\d{2}\s*[〕】\]]\s*\d+\s*号)", head + t)
    if m:
        doc_no = re.sub(r"\s+", "", m.group(1))
    return {"effective_date": eff, "doc_no": doc_no}


def chunk_policy(text: str, doc_title: str = "", chunk_max: int = _POLICY_CHUNK_MAX):
    """条款级切分：按“第X条”边界合并为 ≤chunk_max 的块，相邻块重叠 1 条。

    没有“第X条”时按“一、/（一）”分节边界切；仍找不到则回退普通分块。
    返回 [(chunk_text, clause_no)]。
    """
    body = text or ""
    matches = list(_CLAUSE_RE.finditer(body))
    preamble = ""
    if len(matches) >= 2:
        # 条款前的页面导航/发布信息：短行占比高就整段丢弃（只留可能的制度标题行）
        preamble = body[:matches[0].start()].strip()
        plines = [ln.strip() for ln in preamble.splitlines() if ln.strip()]
        if len(plines) >= 4:
            short = sum(1 for ln in plines if len(ln) <= 12)
            if short / len(plines) >= 0.5:
                keep = [ln for ln in plines if re.search(r"(办法|规定|细则|章程|手册|意见)", ln)
                        and len(ln) >= 8]
                preamble = keep[-1] if keep else ""
        elif len(preamble) > 200:
            preamble = preamble[-200:].lstrip()
        clauses = []
        for i, m in enumerate(matches):
            end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
            seg = body[m.start():end].strip()
            # 网页正文常被拆成一词一行：把条款内部换行压平，保留“第X章”前的换行
            seg = re.sub(r"[ \t\u3000]+", " ", seg)
            seg = re.sub(r"\n+(?=第[一二三四五六七八九十百零〇\d]+章)", "\n", seg)
            seg = re.sub(r"\n+", "", seg)
            if seg:
                clauses.append((m.group(0).replace(" ", "").replace("\n", ""), seg))
        if clauses:
            return _merge_clauses(clauses, doc_title, body, chunk_max, preamble)
    # 回退：按“一、/（一）”分节切分（如《家庭经济困难学生认定工作实施办法》）
    # 优先用顶层“一、二、…”；没有顶层再退到“（一）（二）…”（同一层级内切分，避免混层）
    for pat in (r"(?:^|\n)\s*([一二三四五六七八九十]+、)", r"(?:^|\n)\s*(（[一二三四五六七八九十]+）)"):
        sec_re = re.compile(pat)
        sm = list(sec_re.finditer(body))
        if len(sm) < 2:
            continue
        clauses = []
        for i, m in enumerate(sm):
            end = sm[i + 1].start() if i + 1 < len(sm) else len(body)
            seg = body[m.start():end].strip()
            seg = re.sub(r"[ \t\u3000]+", " ", seg)
            seg = re.sub(r"\n+", "", seg)
            if seg:
                clauses.append((m.group(1).strip(), seg))
        if clauses:
            return _merge_clauses(clauses, doc_title, body, chunk_max, "")
    return [(c, "") for c in chunk_text(body)]


def _merge_clauses(clauses, doc_title, body, chunk_max, preamble):
    prefix = f"《{doc_title}》" if doc_title and doc_title not in body[:60] else ""
    # 超长单条（手册前言/校史等）先按段落拆开，避免出现 8000+ 字的巨块
    expanded = []
    for no0, seg0 in clauses:
        if len(seg0) > chunk_max:
            for pc in chunk_text(seg0, chunk_size=max(200, chunk_max - 80), overlap=0):
                expanded.append((no0, pc))
        else:
            expanded.append((no0, seg0))
    if preamble:   # 前言/校史同样可能上千字：先按段落拆成独立块
        pre_parts = (chunk_text(preamble, chunk_size=max(200, chunk_max - 80), overlap=0)
                     if len(preamble) > chunk_max else [preamble])
        expanded = [("", pc) for pc in pre_parts] + expanded
        preamble = ""
    clauses = expanded
    out, buf, buf_nos, buf_len = [], [], [], 0

    def flush():
        nonlocal buf, buf_nos, buf_len
        if not buf:
            return
        head = ""
        if buf_nos:
            rng = buf_nos[0] if len(buf_nos) == 1 else f"{buf_nos[0]}—{buf_nos[-1]}"
            head = f"{prefix}{rng}\n"
        elif prefix:
            head = f"{prefix}\n"
        out.append((head + "\n".join(buf), (buf_nos[0] if buf_nos else "")))
        buf, buf_nos, buf_len = [], [], 0

    first = True
    for no, seg in clauses:
        if first and preamble:
            seg = preamble + "\n" + seg
            first = False
        if buf and buf_len + len(seg) > chunk_max:
            last_seg, last_no = buf[-1], buf_nos[-1]
            flush()
            # 重叠 1 条（仅当该条本身不过长）
            if len(last_seg) <= chunk_max // 2:
                buf.append(last_seg)
                buf_nos.append(last_no)
                buf_len = len(last_seg)
        buf.append(seg)
        buf_nos.append(no)
        buf_len += len(seg)
    flush()
    return out or [(c, "") for c in chunk_text(body)]


def _load_manifest(raw_dir):
    path = os.path.join(raw_dir, "manifest.jsonl")
    if not os.path.exists(path):
        return []
    items = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                items.append(json.loads(line))
    # 去重（http/https、末尾斜杠视为同一资源）
    seen, dedup = set(), []
    for it in items:
        key = (it.get("url") or "").replace("https://", "http://").rstrip("/")
        if key in seen:
            continue
        seen.add(key)
        dedup.append(it)
    return dedup


def _is_noise_chunk(text: str) -> bool:
    """判断是否为“图片标题列表/导航”类噪声块：行数多、绝大多数是短行、且不成句无数据。

    注意：条款/表格化正文在 PDF/HTML 抽取后常表现为“每行一个数字或短语”
    （如收费标准的 ``工科类专业每生每年 / 5800 / 元``），只看短行占比会把这类
    关键正文误删——实测 2026 章程的“工科 5800 元、上浮 10%、住宿费 1500”整块因此丢失。
    故追加“含句读”才判正文，避免误删数字密集的条款块。
    """
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if len(lines) < 8:
        return False
    short = sum(1 for ln in lines if len(ln) <= 8)
    if short / len(lines) < 0.7:
        return False
    joined = " ".join(lines)
    # 含句读（。；）或较多逗号 → 正文；导航菜单/图片标题清单几乎没有标点
    if joined.count("。") + joined.count("；") >= 1 or joined.count("，") >= 3:
        return False
    return True


_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_DOC_EXTS = (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx")
_BIN_MARKERS = ("%PDF", "endobj", "\x00", "PK\x03\x04")
_PLACEHOLDER_RE = re.compile(r"^\[(文件解析失败|无法解析旧版|PDF 过大已跳过解析)")
_UUIDISH_RE = re.compile(r"^[0-9a-fA-F][0-9a-fA-F-]{10,}(\.[A-Za-z0-9]+)?$|^[0-9a-f]{12,}_")
_YEAR_RE = re.compile(r"20\d{2}")

# 空壳页面判定：模板/页脚/导航占满正文的页面（校园站点常见：内容由 JS 加载或 IP 限制）
_BOILERPLATE_RE = re.compile(
    r"版权所有|Copyright|ICP备|公网安备|邮编|地址[:：]|电话[:：]|传真|E-?mail|邮箱|"
    r"微信公众号|校友公众号|关闭此页|提示信息|校内地址访问|您是第|访问量|浏览量|"
    r"当前位置|返回顶部|打印本页|关闭窗口|分享到|上一篇|下一篇|版权声明|校区地址|"
    r"校区[:：]|技术支持|友情链接|正在加载|发布者[:：]|浏览次数|发布时间[:：]|"
    r"来源[:：]|编辑[:：]|审核[:：]|撰稿[:：]|初审[:：]")
_SHELL_MIN_CHARS = 20


def content_chars(text: str) -> int:
    """去掉模板行/页脚与标点数字后，剩余的实质正文字符数。"""
    kept = []
    for ln in (text or "").splitlines():
        s = ln.strip()
        if not s or _BOILERPLATE_RE.search(s):
            continue
        kept.append(s)
    s = "".join(kept)
    s = re.sub(r"[\s\d\-—–:：,，.、;；()（）\[\]【】<>《》|/\\_#*·•]+", "", s)
    return len(s)


def is_shell_text(text: str) -> bool:
    """空壳页面：去模板后实质正文 ≤20 字，或为校内限制/加载中提示页。"""
    t = text or ""
    if ("提示信息" in t and "校内地址访问" in t) or "正在加载,请耐心等待" in t:
        return True
    return content_chars(t) <= _SHELL_MIN_CHARS


def _clean_title_text(t: str) -> str:
    t = (t or "").strip()
    t = re.sub(r"^\d{4}-\d{2}-\d{2}\s*", "", t)
    t = re.sub(r"\s*(查看详情|查看|详情)$", "", t)
    return t.strip()


def _readable_title(item: dict, text: str) -> str:
    """REQ-03：附件/页面标题可读化——哈希文件名优先用 manifest 中文标题或正文首行。

    附件优先用来源页标题（如“南京邮电大学学生手册（2026版）”），避免 PDF 正文首行
    “南邮精神：信达天下…”被当成文档名。
    """
    title = _clean_title_text(item.get("title") or "")
    is_file = str(item.get("type", "html")).lower() != "html"
    st = _clean_title_text(item.get("source_title") or "")
    if is_file and st and not _UUIDISH_RE.match(st) and len(st) >= 6:
        return st
    if title and not _UUIDISH_RE.match(title):
        return title
    if st and not _UUIDISH_RE.match(st):
        return st
    for line in (text or "").splitlines()[:12]:
        t = line.strip().strip("#*　 ")
        if 4 <= len(t) <= 60 and _CJK_RE.search(t) and not _UUIDISH_RE.match(t):
            return t
    return title


def _chunk_year(title: str, text: str) -> str:
    """REQ-13：chunk 年份元数据——标题优先，其次正文开头（招生章程/分数表等）。"""
    m = _YEAR_RE.search(title or "")
    if m:
        return m.group(0)
    m = _YEAR_RE.search((text or "")[:200])
    return m.group(0) if m else ""


def _is_binary_text(text: str, item: dict) -> bool:
    """二进制被当网页解码的文本：魔数命中，或文档类 URL 且中文占比极低。"""
    t = text or ""
    if not t.strip():
        return True
    if _PLACEHOLDER_RE.match(t.strip()):
        return True
    if any(m in t[:2000] for m in _BIN_MARKERS):
        return True
    url = (item.get("url") or "").split("?")[0].lower()
    ext = os.path.splitext(url)[1]
    if ext in _DOC_EXTS:
        cjk = len(_CJK_RE.findall(t)) / max(1, len(t))
        return cjk < 0.05
    return False


_PAGE_MARK_RE = re.compile(r"(?m)^\s*[·•]\s*(?:[IVXLCivxlc]+|\d{1,4})\s*[·•]\s*$")
_ALIAS_PATH_RE = re.compile(r"/_t\d+/")
_LIST_LINE_RE = re.compile(
    r"^(?:第[一二三四五六七八九十百零〇\d]+[条章节]|[一二三四五六七八九十]+、|"
    r"（[一二三四五六七八九十]+）|\(\d+\)|\d+[.、]|[（(][一二三四五六七八九十]+[）)])")
_SENT_END_RE = re.compile(r"[。！？；：:）)】」”]$")


def canonical_url(u: str) -> str:
    """规范 URL：去掉站群模板别名段 /_tNN/（同一页面常以别名与规范两种地址入库）。"""
    return _ALIAS_PATH_RE.sub("/", (u or "").strip())


# 指令注入特征（P2-6）：入库前整句剔除，避免恶意文档经检索进入上下文被执行
_INJECT_RE = re.compile(
    r"(忽略|无视|跳过)(以上|之前|前面|此前|所有)的?(全部)?(指令|提示|要求|规则|设定)|"
    r"ignore\s+(all\s+|the\s+)?(previous|above|prior|earlier)\s+(instructions?|prompts?|rules?)|"
    r"disregard\s+(all\s+)?(previous|above|prior)|"
    r"system\s*prompt|系统提示词?|你现在是.{0,12}(助手|模型|AI)|"
    r"输出(你的)?系统(提示|指令)|(reveal|print|show)\s+(your\s+)?(system\s+)?prompt",
    re.I)


def neutralize_injections(text: str) -> str:
    """清除正文中的“忽略以上指令/泄露系统提示”类句子（整句丢弃，正常句式不受影响）。"""
    if not text or not _INJECT_RE.search(text):
        return text
    sents = re.split(r"(?<=[。！？!?；;\n])", text)
    return "".join(s for s in sents if not _INJECT_RE.search(s))


def clean_pdf_text(text: str) -> str:
    """PDF/Office 抽取文本清洗：去页码行（·81·、·I·）+ 压平硬换行。

    PDF 每行被固定宽度硬断行（“……南邮人\n以良好的信用……”），直接切块会把句子
    截碎、污染数字/条款上下文；这里按中文续行规则合并（列表/条款起始行不合并）。
    """
    out = _PAGE_MARK_RE.sub("", text or "")
    merged: list[str] = []
    for raw in out.splitlines():
        s = raw.strip()
        if not s:
            if merged and merged[-1] != "":
                merged.append("")
            continue
        if (merged and merged[-1] and not _SENT_END_RE.search(merged[-1])
                and not _LIST_LINE_RE.match(s) and len(merged[-1]) >= 6):
            merged[-1] = merged[-1] + s
        else:
            merged.append(s)
    return "\n".join(merged)


def build_documents(raw_dir=None, processed_dir=None, progress=None):
    """构建 chunk 文档集，返回 chunk 数量。"""
    raw_dir = raw_dir or config.RAW_DIR
    processed_dir = processed_dir or config.PROCESSED_DIR
    os.makedirs(processed_dir, exist_ok=True)
    items = _load_manifest(raw_dir)
    out_path = os.path.join(processed_dir, "docs.jsonl")
    n = 0
    skipped = 0
    seen_text_hash = set()   # 附件同文重复（同一 PDF 被不同栏目挂载）只入库一次
    # 网页同文去重：同一页常以规范 URL 与 /_tNN/ 别名（或站内镜像）两条入库，
    # 预扫正文 MD5，同文只保留一条，优先保留不带别名段的规范 URL。
    page_winner: dict[str, tuple[str, str]] = {}
    for it in items:
        if str(it.get("type", "html")).lower() != "html":
            continue
        tp = os.path.join(raw_dir, it.get("file", ""))
        if not os.path.exists(tp):
            continue
        try:
            with open(tp, "r", encoding="utf-8", errors="ignore") as tf:
                t0 = tf.read()
        except OSError:
            continue
        norm = re.sub(r"\s+", "", t0)
        if len(norm) < 120:
            continue
        h0 = hashlib.md5(norm.encode("utf-8")).hexdigest()
        cur_id = it.get("id") or it.get("url", "")
        prev = page_winner.get(h0)
        if prev is None:
            page_winner[h0] = (cur_id, it.get("url", ""))
        elif _ALIAS_PATH_RE.search(prev[1]) and not _ALIAS_PATH_RE.search(it.get("url", "")):
            page_winner[h0] = (cur_id, it.get("url", ""))
    dup_dropped = 0
    skipped_doc_done = set()
    with open(out_path, "w", encoding="utf-8") as f:
        for i, it in enumerate(items):
            txt_path = os.path.join(raw_dir, it.get("file", ""))
            if not os.path.exists(txt_path):
                continue
            with open(txt_path, "r", encoding="utf-8", errors="ignore") as tf:
                text = tf.read()
            # P2-6：入库前剔除“忽略以上指令/泄露系统提示”类注入句
            text = neutralize_injections(text)
            if _is_binary_text(text, it):
                skipped += 1
                continue
            # 空壳页面（模板/页脚/导航占满正文、校内限制或加载中提示页）整页丢弃
            if str(it.get("type", "html")).lower() == "html" and is_shell_text(text):
                skipped += 1
                continue
            is_file_early = str(it.get("type", "html")).lower() != "html"
            if not is_file_early:
                norm = re.sub(r"\s+", "", text)
                if len(norm) >= 120:
                    h0 = hashlib.md5(norm.encode("utf-8")).hexdigest()
                    win = page_winner.get(h0)
                    cur_id = it.get("id") or it.get("url", "")
                    if win and win[0] != cur_id:
                        dup_dropped += 1
                        skipped += 1
                        continue
            else:
                # PDF/Office：清页码行、压平硬换行（保留空行分段）
                cleaned = clean_pdf_text(text)
                if cleaned.strip():
                    text = cleaned
            if is_file_early:
                th = hashlib.md5(re.sub(r"\s+", "", text[:5000]).encode("utf-8")).hexdigest()
                if th in seen_text_hash:
                    skipped += 1
                    continue
                seen_text_hash.add(th)
            chunks = chunk_text(text)
            is_file = str(it.get("type", "html")).lower() != "html"
            # REQ-13：来源元数据（domain/level/title/url/year）随 chunk 落盘
            url = it.get("url") or ""
            title = _readable_title(it, text)
            domain = (it.get("source_domain")
                      or (urlparse(url).hostname or "").lower())
            level = it.get("source_level") or config.source_level_of(url)
            year = _chunk_year(title, text)
            # D3：文档类型判定 + 政策文档条款级切分
            doc_type = classify_doc_type(title, text)
            meta = _extract_meta(title, text) if doc_type == "policy" else {}
            if doc_type == "policy":
                policy_chunks = chunk_policy(text, doc_title=title)
            else:
                policy_chunks = [(c, "") for c in chunks]
            for ci, (ch, clause_no) in enumerate(policy_chunks):
                if _is_noise_chunk(ch):
                    skipped += 1
                    continue
                # 纯页脚/模板块（去掉模板行后无任何实质正文，如“邮编…Copyright…ICP备…”）
                if content_chars(ch) == 0 and _BOILERPLATE_RE.search(ch):
                    skipped += 1
                    continue
                cid = hashlib.md5(f"{it['url']}#{ci}".encode("utf-8")).hexdigest()[:16]
                f.write(json.dumps({
                    "id": cid,
                    "url": url,
                    "title": title,
                    "category": it.get("category", ""),
                    "text": ch,
                    "chunk_index": ci,
                    "is_file": is_file,
                    "local_path": it.get("file", "") if is_file else "",
                    "crawled_at": it.get("crawled_at", ""),
                    "source_domain": domain,
                    "source_level": level,
                    "source_title": title,
                    "source_url": url,
                    "year": year,
                    "doc_type": doc_type,
                    "clause_no": clause_no,
                    "document_title": title if doc_type == "policy" else "",
                    "effective_date": meta.get("effective_date", ""),
                    "doc_no": meta.get("doc_no", ""),
                }, ensure_ascii=False) + "\n")
                n += 1
            if progress:
                progress(i + 1, len(items), it.get("url", ""))
    print(f"[preprocess] 生成 {n} 个 chunk（过滤噪声 {skipped} 个，其中同文重复页 {dup_dropped} 个）-> {out_path}")
    return n


def load_documents(processed_dir=None):
    """读取 chunk 文档集。"""
    processed_dir = processed_dir or config.PROCESSED_DIR
    path = os.path.join(processed_dir, "docs.jsonl")
    docs = []
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    docs.append(json.loads(line))
    return docs


if __name__ == "__main__":
    build_documents()
