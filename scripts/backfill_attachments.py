# -*- coding: utf-8 -*-
"""D1 附件回补：扫描已抓取页面的原始 HTML，回补当时漏下载的附件（PDF/Word/Excel）。

背景：早期 CRAWL_MAX_FILES 全局上限用满后，后续页面里的附件不再下载；且部分页面
（如学生处的政策页）把 PDF 放在 iframe/embed/脚本变量里，不是 <a href>，旧爬虫识别不到。
本脚本对 data/raw/pages/*.html 做**全文正则扫描**（不限 <a>），对缺失附件下载→解析文本→
追加 manifest（带 source_title / source_url），幂等可重跑。

用法::

    python scripts/backfill_attachments.py            # 扫描全部已抓页面并回补
    python scripts/backfill_attachments.py --dry-run  # 只统计缺失，不下载
    python scripts/backfill_attachments.py --limit 20 # 最多下载 N 个
"""
from __future__ import annotations

import argparse
import hashlib
import html as _html
import json
import os
import re
import sys
import time
from urllib.parse import urljoin, urlparse

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import config  # noqa: E402
from src.crawler import (Crawler, _manifest_key, _readable_attachment_title,  # noqa: E402
                         extract_file_text)

# 原始 HTML 中任意位置的校内附件路径（含 iframe/embed/script 内嵌）
_ATTACH_RE = re.compile(
    r"(?:https?:)?(?:\\?/){1,2}(?:[a-z0-9.-]*njupt\.edu\.cn)?(?:\\?/)?_upload\\?/"
    r"[^\"'<>\s\\]+?\.(?:pdf|docx?|xlsx?|xls|pptx?)",
    re.I)
_UUID_RE = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.I)
PH_RE = re.compile(r"^\[(文件解析失败|无法解析旧版|PDF 过大已跳过解析)")


def load_manifest(raw_dir=None):
    raw_dir = raw_dir or config.RAW_DIR
    path = os.path.join(raw_dir, "manifest.jsonl")
    rows = []
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except Exception:
                        continue
    return rows


def manifest_keys(rows):
    """已入库附件的去重键：URL 归一化键 + 文件名 UUID/文件名。"""
    urls, names = set(), set()
    for m in rows:
        urls.add(_manifest_key(m.get("url") or ""))
        for v in (m.get("file_name"), os.path.basename((m.get("url") or "").split("?")[0])):
            if v:
                names.add(v)
                u = _UUID_RE.search(v)
                if u:
                    names.add(u.group(1).lower())
    return urls, names


def attachment_key(url):
    base = os.path.basename(urlparse(url).path)
    u = _UUID_RE.search(base)
    return (u.group(1).lower() if u else base.lower())


def iter_attachments(page_html, page_url):
    """从页面原始 HTML 中抽取全部附件绝对 URL（去重，保持出现顺序）。"""
    text = _html.unescape(page_html or "")
    seen, out = set(), []
    for m in _ATTACH_RE.finditer(text):
        raw = m.group(0).replace("\\/", "/").replace("\\", "/")
        # 补齐协议相对 URL
        if raw.startswith("//"):
            raw = "https:" + raw
        full = urljoin(page_url, raw)
        parsed = urlparse(full)
        if parsed.scheme not in ("http", "https"):
            continue
        host = (parsed.hostname or "").lower()
        if not host.endswith("njupt.edu.cn"):
            continue
        full = full.split("#")[0]
        key = _manifest_key(full)
        if key in seen:
            continue
        seen.add(key)
        out.append(full)
    return out


def _page_title(html_text):
    m = re.search(r"<title[^>]*>(.*?)</title>", html_text or "", re.I | re.S)
    if not m:
        return ""
    import html as h
    t = re.sub(r"\s+", " ", h.unescape(m.group(1))).strip()
    return t


def download_attachment(crawler, url, source_title="", category="政策文件"):
    """下载单个附件并解析文本，写入 manifest；返回 manifest 条目或 None。"""
    ext = os.path.splitext(urlparse(url).path)[1].lower()
    if ext not in config.DOWNLOAD_EXTS:
        return None
    name = os.path.basename(urlparse(url).path) or f"file{ext}"
    h = hashlib.md5(url.encode("utf-8")).hexdigest()[:16]
    dest = os.path.join(crawler.files_dir, f"{h}_{name}")
    txt_path = dest + ".txt"
    text = ""
    if not os.path.exists(dest):
        try:
            r = crawler.session.get(url, timeout=crawler.timeout, stream=True)
            if r.status_code != 200:
                print(f"[attach][warn] HTTP {r.status_code} {url}")
                return None
            content = b""
            for chunk in r.iter_content(1 << 16):
                content += chunk
                if len(content) > crawler.max_pdf_bytes:
                    print(f"[attach][warn] 文件过大跳过 {url}")
                    return None
            with open(dest, "wb") as f:
                f.write(content)
        except Exception as exc:  # noqa: BLE001
            print(f"[attach][warn] 下载失败 {url}: {type(exc).__name__} {exc}")
            return None
    if not os.path.exists(txt_path) or os.path.getsize(txt_path) < 40:
        text = extract_file_text(dest)
        with open(txt_path, "w", encoding="utf-8") as f:
            f.write(text)
    else:
        with open(txt_path, "r", encoding="utf-8", errors="ignore") as f:
            text = f.read()
    if PH_RE.match((text or "").strip()) or len((text or "").strip()) < 20:
        print(f"[attach][warn] 解析为空/占位：{name}")
        return None
    # 标题优先用来源页标题（如“南京邮电大学学生手册（2026版）”），比正文首行更可读
    if source_title and len(source_title.strip()) >= 6:
        readable = source_title.strip()
    else:
        readable = _readable_attachment_title(text) or source_title or name
    entry = {
        "id": h, "url": url, "title": readable,
        "source_title": source_title or readable, "file_name": name,
        "category": category, "type": ext.lstrip("."), "depth": 0,
        "file": os.path.relpath(txt_path, crawler.raw_dir),
        "crawled_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source_domain": (urlparse(url).hostname or "").lower(),
        "source_level": config.source_level_of(url),
    }
    with crawler._lock:
        crawler.manifest.append(entry)
    crawler.files_downloaded += 1
    return entry


def recover_doc_texts(entries):
    """旧版 .doc 用 Word COM 批量转文本（Windows 环境）。"""
    items = []
    for e in entries:
        if (e.get("type") or "").lower() != "doc":
            continue
        txt = os.path.join(config.RAW_DIR, e["file"].replace("/", os.sep))
        binary = txt[:-4]
        if os.path.exists(binary):
            items.append((binary, txt))
    if not items:
        return 0
    try:
        from scripts.recover_attachments import word_text_batch
    except Exception as exc:  # noqa: BLE001
        print(f"[doc][skip] 无法加载 Word COM 工具：{exc}")
        return 0
    print(f"[doc] Word COM 转换 {len(items)} 个 .doc ...", flush=True)
    texts = word_text_batch(items)
    ok = 0
    for binary, txt in items:
        t = texts.get(binary, "")
        if len((t or "").strip()) >= 20:
            with open(txt, "w", encoding="utf-8") as f:
                f.write(t)
            ok += 1
    print(f"[doc] 成功 {ok}/{len(items)}")
    return ok


def backfill(dry_run=False, limit=0, only_pages=None):
    crawler = Crawler()
    crawler.download_files = False
    crawler.delay = 0.05
    rows = load_manifest()
    urls, names = manifest_keys(rows)
    by_id = {m.get("id"): m for m in rows if m.get("type") == "html"}
    pages_dir = crawler.pages_dir
    tasks = []
    for fn in sorted(os.listdir(pages_dir)):
        if not fn.endswith(".html"):
            continue
        pid = fn[:-5]
        meta = by_id.get(pid)
        if not meta:
            continue
        page_url = meta.get("url") or ""
        if only_pages and not any(k in page_url for k in only_pages):
            continue
        with open(os.path.join(pages_dir, fn), "r", encoding="utf-8", errors="ignore") as f:
            page_html = f.read()
        page_title = _page_title(page_html) or meta.get("title") or ""
        for url in iter_attachments(page_html, page_url):
            if _manifest_key(url) in urls or attachment_key(url) in names:
                continue
            tasks.append((url, page_title, meta.get("category") or "文件"))
    print(f"[backfill] 已抓页面 {len(pages_dir)}，待回补附件 {len(tasks)} 个")
    if dry_run:
        for url, title, _cat in tasks[:50]:
            print("  ", title[:24], "|", url[:110])
        return 0
    if limit:
        tasks = tasks[:limit]
    added = []
    for i, (url, title, cat) in enumerate(tasks, 1):
        if _manifest_key(url) in urls:
            continue
        entry = download_attachment(crawler, url, source_title=title, category=cat)
        if entry:
            added.append(entry)
            urls.add(_manifest_key(url))
            names.add(attachment_key(url))
            print(f"[{i}/{len(tasks)}] OK {entry['title'][:30]} <- {title[:24]}", flush=True)
        time.sleep(0.02)
    if added:
        recover_doc_texts(added)
        crawler._save_manifest()
    print(f"[backfill] 新增附件 {len(added)} 个")
    return len(added)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--pages", default="", help="只回补 URL 含指定关键词的页面（逗号分隔）")
    args = ap.parse_args()
    only = [x.strip() for x in args.pages.split(",") if x.strip()] or None
    backfill(dry_run=args.dry_run, limit=args.limit, only_pages=only)


if __name__ == "__main__":
    main()
