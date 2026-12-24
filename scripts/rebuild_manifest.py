# -*- coding: utf-8 -*-
"""从历史索引/处理结果重建 data/raw/manifest.jsonl（旧数据基线）。

历史背景：src/crawler.py 的 _save_manifest() 曾以 "w" 模式覆盖 manifest，导致
data/index/docs.jsonl 记录的 400+ 页面失去 manifest 条目，检索索引因此只覆盖少量数据。

本脚本不联网，完全依据本地文件恢复 URL：
1) 读取 data/index/docs.jsonl 与 data/processed/docs.jsonl 的 URL（并集去重）；
2) 对 URL 用 md5(url)[:16] 定位 data/raw/pages/<h>.txt / files/<h>_*；
3) 对 docs 未覆盖的页面，用已保存 HTML 的本地链接图 BFS 反推 URL（urljoin+去碎片+限域）；
4) 同样从本地 HTML 的出链恢复附件 URL，与 files/<h>_* 对应；
5) 只保留文件真实存在的条目，按 URL 归一化去重后写 manifest.jsonl 与 manifest_baseline.jsonl。

用法：python scripts/rebuild_manifest.py [--dry-run]
"""
import os
import re
import sys
import json
import time
import hashlib
import argparse
from urllib.parse import urljoin, urlparse, urldefrag

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "vendor"))

import config  # noqa: E402

PAGES_DIR = os.path.join(config.RAW_DIR, "pages")
FILES_DIR = os.path.join(config.RAW_DIR, "files")
MANIFEST = os.path.join(config.RAW_DIR, "manifest.jsonl")
BASELINE = os.path.join(config.RAW_DIR, "manifest_baseline.jsonl")

A_RE = re.compile(r"""href\s*=\s*["']([^"']+)["']""", re.I)
TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)

_SKIP_EXT = (".css", ".js", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".svg",
             ".woff", ".woff2", ".ttf", ".eot", ".mp4", ".mp3", ".zip", ".rar",
             ".7z", ".exe", ".apk")
_SKIP_PATHS = ("javascript:", "mailto:", "#", "tel:")

# 域名 -> 类别（仅用于 docs 中缺失 category 的条目）
DOMAIN_CATEGORY = {
    "www.njupt.edu.cn": "学校主页",
    "xxgk.njupt.edu.cn": "学校概况",
    "jwc.njupt.edu.cn": "本科教学",
    "pg.njupt.edu.cn": "本科教学",
    "zs.njupt.edu.cn": "招生",
    "yzb.njupt.edu.cn": "招生",
    "lib.njupt.edu.cn": "图书馆",
    "xsc.njupt.edu.cn": "学生事务",
    "gzzd.njupt.edu.cn": "办事指南",
    "ygb.njupt.edu.cn": "研究生",
    "yjs.njupt.edu.cn": "研究生",
    "hqc.njupt.edu.cn": "后勤保障",
    "bwc.njupt.edu.cn": "安全保卫",
    "dag.njupt.edu.cn": "档案馆",
    "xyh.njupt.edu.cn": "校友",
    "tyb.njupt.edu.cn": "体育",
    "tw.njupt.edu.cn": "团委",
    "youth.njupt.edu.cn": "团委",
    "job.njupt.edu.cn": "就业",
    "nic.njupt.edu.cn": "网络信息",
    "gjjl.njupt.edu.cn": "国际交流",
    "exchange.njupt.edu.cn": "国际交流",
    "xyy.njupt.edu.cn": "校医院",
    "zbb.njupt.edu.cn": "招标",
    "gonghui.njupt.edu.cn": "工会",
    "llxx.njupt.edu.cn": "理论学习",
    # 外部权威源（REQ-10/11：L2—L4，采集默认关闭，见 config.SOURCE_SITES）
    "jseea.cn": "招生数据",
    "gaokao.chsi.com.cn": "招生数据",
    "chsi.com.cn": "招生数据",
    "ncss.cn": "就业数据",
    "stats.moe.gov.cn": "教育统计",
    "moe.gov.cn": "教育统计",
}


def md5u(url: str) -> str:
    return hashlib.md5(url.encode("utf-8")).hexdigest()[:16]


def url_key(url: str) -> str:
    """URL 归一化：https→http，去尾部斜杠（用于去重）。"""
    return (url or "").replace("https://", "http://").rstrip("/")


def rel(path: str) -> str:
    return os.path.relpath(path, config.RAW_DIR)


def category_for(url: str) -> str:
    host = urlparse(url).netloc.lower()
    if host in DOMAIN_CATEGORY:
        return DOMAIN_CATEGORY[host]
    for d, c in DOMAIN_CATEGORY.items():
        if host.endswith("." + d):
            return c
    return "其他"


def html_title(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            head = f.read(200000)
        m = TITLE_RE.search(head)
        if m:
            t = re.sub(r"\s+", " ", m.group(1)).strip()
            t = t.replace("&nbsp;", " ")
            if t:
                return t[:120]
    except Exception:
        pass
    return ""


def txt_first_line(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            for _ in range(5):
                line = f.readline().strip()
                if line:
                    return line[:120]
    except Exception:
        pass
    return ""


def mtime_str(path: str) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(os.path.getmtime(path)))
    except Exception:
        return ""


def index_docs_urls():
    """收集历史 docs 中的条目：url -> {title, category, is_file, local_path, crawled_at}。"""
    out = {}
    for p in (os.path.join(config.INDEX_DIR, "docs.jsonl"),
              os.path.join(config.PROCESSED_DIR, "docs.jsonl")):
        if not os.path.exists(p):
            continue
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                u = (d.get("url") or "").strip()
                if not u or u in out:
                    continue
                out[u] = {
                    "title": d.get("title", ""),
                    "category": d.get("category", ""),
                    "is_file": bool(d.get("is_file")),
                    "local_path": d.get("local_path", ""),
                    "crawled_at": d.get("crawled_at", ""),
                }
    return out


def norm_link(base: str, href: str):
    href = (href or "").strip()
    if not href or href.lower().startswith(_SKIP_PATHS):
        return None
    u = urldefrag(urljoin(base, href))[0]
    p = urlparse(u)
    if p.scheme not in ("http", "https"):
        return None
    if not any(p.netloc.endswith(d) or p.netloc == d for d in config.ALLOWED_DOMAINS):
        return None
    if u.lower().endswith(_SKIP_EXT):
        return None
    return u


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if not os.path.isdir(PAGES_DIR):
        print(f"[rebuild] 找不到 {PAGES_DIR}")
        return 1

    page_txt = {n.split(".")[0]: n for n in os.listdir(PAGES_DIR) if n.endswith(".txt")}
    page_html = {n.split(".")[0]: n for n in os.listdir(PAGES_DIR) if n.endswith(".html")}
    file_entries = {}  # hash -> txt name
    for n in os.listdir(FILES_DIR):
        if n.endswith(".txt"):
            file_entries.setdefault(n.split("_")[0], n)
    print(f"[rebuild] pages(txt)={len(page_txt)} pages(html)={len(page_html)} file(txt)={len(file_entries)}")

    docs = index_docs_urls()
    print(f"[rebuild] docs 记录 URL 数: {len(docs)}")

    # ---------- 1) docs 中可直接映射的页面 / 附件 ----------
    entries = {}
    orphans = 0
    for u, info in docs.items():
        h = md5u(u)
        if not info["is_file"] and h in page_txt:
            entries[u] = ("html", page_txt[h], info)
        elif info["is_file"] and h in file_entries:
            entries[u] = ("file", file_entries[h], info)
        else:
            orphans += 1
    print(f"[rebuild] docs 直接映射成功: {len(entries)}（未映射 {orphans}，多为附件或旧 URL）")

    # ---------- 2) 本地 HTML 链接图 BFS 恢复页面 URL ----------
    url_by_hash = {md5u(u): u for u in entries}
    frontier, recovered = [], 0
    for u in entries:
        if md5u(u) in page_html:
            frontier.append(u)
    rounds = 0
    while frontier and rounds < 30:
        rounds += 1
        newly = []
        for u in frontier:
            h = md5u(u)
            fname = page_html.get(h)
            if not fname:
                continue
            try:
                with open(os.path.join(PAGES_DIR, fname), "r", encoding="utf-8", errors="ignore") as f:
                    html = f.read()
            except Exception:
                continue
            for m in A_RE.finditer(html):
                nu = norm_link(u, m.group(1))
                if not nu:
                    continue
                nh = md5u(nu)
                if nh in page_html and nh not in url_by_hash:
                    url_by_hash[nh] = nu
                    entries[nu] = ("html", page_txt.get(nh, ""), None)
                    newly.append(nu)
                    recovered += 1
        frontier = newly
    print(f"[rebuild] 本地链接图恢复页面 URL: {recovered}（剩余未覆盖页面 {len(set(page_txt) - set(url_by_hash))}）")

    # ---------- 3) 从本地 HTML 出链恢复附件 URL ----------
    dl_exts = tuple(config.DOWNLOAD_EXTS)
    file_recovered = 0
    for u in list(entries):
        if entries[u][0] != "html":
            continue
        fname = page_html.get(md5u(u))
        if not fname:
            continue
        try:
            with open(os.path.join(PAGES_DIR, fname), "r", encoding="utf-8", errors="ignore") as f:
                html = f.read()
        except Exception:
            continue
        for m in A_RE.finditer(html):
            href = m.group(1).strip()
            if not href or not href.lower().split("?")[0].endswith(dl_exts):
                continue
            full = urldefrag(urljoin(u, href))[0]
            fh = md5u(full)
            if fh in file_entries and full not in entries:
                entries[full] = ("file", file_entries[fh], None)
                file_recovered += 1
    print(f"[rebuild] 从本地 HTML 恢复附件 URL: {file_recovered}")

    # ---------- 4) 生成 manifest 条目 ----------
    out = []
    is_docs = {}
    stat = {"html": 0, "file": 0}
    for u, (kind, local, info) in entries.items():
        path = os.path.join(PAGES_DIR, local) if kind == "html" else os.path.join(FILES_DIR, local)
        if not local or not os.path.exists(path):
            continue
        if kind == "html":
            try:
                if os.path.getsize(path) < 10:
                    continue
            except OSError:
                continue
            title = (info or {}).get("title") or html_title(os.path.join(PAGES_DIR, page_html.get(md5u(u), ""))) \
                or txt_first_line(path)
            cat = (info or {}).get("category") or category_for(u)
            etype = "html"
        else:
            base = local[:-4] if local.endswith(".txt") else local
            ext = os.path.splitext(base)[1].lstrip(".").lower() or "file"
            title = os.path.basename(base)
            cat = "文件"
            etype = ext
        out.append({
            "id": md5u(u),
            "url": u,
            "title": title or "",
            "category": cat,
            "type": etype,
            "depth": 0,
            "file": rel(path),
            "crawled_at": (info or {}).get("crawled_at") or mtime_str(path),
        })
        is_docs[u] = info is not None
        stat[kind] += 1

    # 同一资源可能同时以 http/https 出现：按 url_key 去重，优先保留历史 docs 条目
    dedup = {}
    for e in out:
        k = url_key(e["url"])
        old = dedup.get(k)
        if old is None:
            dedup[k] = e
            continue
        old_docs = is_docs.get(old["url"], False)
        new_docs = is_docs.get(e["url"], False)
        if (new_docs, e["url"].startswith("https://")) > (old_docs, old["url"].startswith("https://")):
            dedup[k] = e
    out = list(dedup.values())
    print(f"[rebuild] url_key 去重后条目: {len(out)}（去掉 {sum(stat.values()) - len(out)} 条 http/https 重复）")

    # ---------- 5) 并入已有 manifest（不丢最新条目） ----------
    existing = []
    if os.path.exists(MANIFEST):
        with open(MANIFEST, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        existing.append(json.loads(line))
                    except Exception:
                        pass
    keys = {url_key(e["url"]) for e in out}
    added = 0
    for e in existing:
        k = url_key(e.get("url", ""))
        if k and k not in keys:
            p = os.path.join(config.RAW_DIR, e.get("file", ""))
            if os.path.exists(p):
                out.append(e)
                keys.add(k)
                added += 1
    print(f"[rebuild] 保留已有 manifest 独有条目: {added}")

    # 去重 + 排序，保证可复现
    out.sort(key=lambda x: (x["category"], x["url"]))
    print(f"[rebuild] 最终条目: {len(out)}（页面 {stat['html']}，附件 {stat['file']}）")

    if args.dry_run:
        return 0
    for path in (BASELINE, MANIFEST):
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            for e in out:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
        print(f"[rebuild] 已写入 {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
