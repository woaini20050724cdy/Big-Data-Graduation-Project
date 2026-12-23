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


def build_documents(raw_dir=None, processed_dir=None, progress=None):
    """构建 chunk 文档集，返回 chunk 数量。"""
    raw_dir = raw_dir or config.RAW_DIR
    processed_dir = processed_dir or config.PROCESSED_DIR
    os.makedirs(processed_dir, exist_ok=True)
    items = _load_manifest(raw_dir)
    out_path = os.path.join(processed_dir, "docs.jsonl")
    n = 0
    skipped = 0
    with open(out_path, "w", encoding="utf-8") as f:
        for i, it in enumerate(items):
            txt_path = os.path.join(raw_dir, it.get("file", ""))
            if not os.path.exists(txt_path):
                continue
            with open(txt_path, "r", encoding="utf-8", errors="ignore") as tf:
                text = tf.read()
            if _is_binary_text(text, it):
                skipped += 1
                continue
            chunks = chunk_text(text)
            is_file = str(it.get("type", "html")).lower() != "html"
            for ci, ch in enumerate(chunks):
                if _is_noise_chunk(ch):
                    skipped += 1
                    continue
                cid = hashlib.md5(f"{it['url']}#{ci}".encode("utf-8")).hexdigest()[:16]
                f.write(json.dumps({
                    "id": cid,
                    "url": it.get("url"),
                    "title": it.get("title", ""),
                    "category": it.get("category", ""),
                    "text": ch,
                    "chunk_index": ci,
                    "is_file": is_file,
                    "local_path": it.get("file", "") if is_file else "",
                    "crawled_at": it.get("crawled_at", ""),
                }, ensure_ascii=False) + "\n")
                n += 1
            if progress:
                progress(i + 1, len(items), it.get("url", ""))
    print(f"[preprocess] 生成 {n} 个 chunk（过滤噪声 {skipped} 个）-> {out_path}")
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
