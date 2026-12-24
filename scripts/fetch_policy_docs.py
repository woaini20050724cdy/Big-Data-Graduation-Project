# -*- coding: utf-8 -*-
"""D2 政策文档定向补采：按栏目清单抓取制度详情页与其附件（PDF/Word），幂等可重跑。

覆盖（均为校内 L1 官方源）：
- 教务处 jwc：规章制度 / 学校 / 学生培养（转专业管理办法 2025、学籍、考试、选课、推免、学位…）
- 学生处 xsc：政策规定 / 奖助管理 / 服务指南（学生手册 2026、综测、困难认定、勤工助学、评优…）
- 研究生院 ygb：规章制度 / 资助服务 / 事务管理（研究生国奖/助学金/学业奖学金办法…）

用法::

    python scripts/fetch_policy_docs.py             # 增量补采（已入库的详情页跳过）
    python scripts/fetch_policy_docs.py --dry-run   # 只列出将抓取的详情页
    python scripts/fetch_policy_docs.py --site jwc  # 只跑某一站点
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
import time
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import config  # noqa: E402
from src.crawler import Crawler, _manifest_key, decode_bytes  # noqa: E402
from scripts.backfill_attachments import (attachment_key, download_attachment,  # noqa: E402
                                          iter_attachments, load_manifest,
                                          manifest_keys, recover_doc_texts)

# 栏目种子：(list_url, category, site)
COLUMNS = [
    ("https://jwc.njupt.edu.cn/1746/list.htm", "本科教学", "jwc"),
    ("https://jwc.njupt.edu.cn/1751/list.htm", "本科教学", "jwc"),
    ("https://jwc.njupt.edu.cn/1755/list.htm", "本科教学", "jwc"),
    ("https://xsc.njupt.edu.cn/1158/list.htm", "学生事务", "xsc"),
    ("https://xsc.njupt.edu.cn/jzgl/list.htm", "学生事务", "xsc"),
    ("https://xsc.njupt.edu.cn/1154/list.htm", "学生事务", "xsc"),
    ("https://ygb.njupt.edu.cn/3786/list.htm", "研究生", "ygb"),
    ("https://ygb.njupt.edu.cn/zzfw/list.htm", "研究生", "ygb"),
    ("https://ygb.njupt.edu.cn/swgl/list.htm", "研究生", "ygb"),
]

# 详情页链接特征（学校站点常见格式 /2025/0926/c1746a289496/page.htm）
_DETAIL_RE = re.compile(r"/20\d{2}/\d{4}/c\d+a\d+/page\.htm", re.I)

# 制度/政策类标题关键词（过滤新闻、活动、下载表格等）
_POLICY_KW = (
    "转专业", "学籍", "学位", "推免", "免试", "考试", "选课", "课程", "缓考", "重修",
    "评优", "评奖", "奖", "助", "困难", "勤工", "德育", "综测", "综合素质", "学生手册",
    "管理办法", "实施细则", "规定", "办法", "细则", "章程", "违纪", "处分", "申诉",
    "资助", "贷款", "绿色通道", "优秀", "评选", "认定", "测评", "表彰", "培养方案",
    "教学管理", "毕业", "结业", "学分", "收费", "保险", "医保", "宿舍", "公寓",
)
# 明显不需要的（新闻/活动/名单公示）
_SKIP_KW = ("举行", "召开", "活动", "名单公示", "拟获得者", "拟推荐", "结果公布",
            "比赛", "竞赛", "论坛", "会议", "讲座", "招聘", "夏令营")


def _is_policy_title(title: str) -> bool:
    t = title or ""
    if any(k in t for k in _SKIP_KW):
        return False
    return any(k in t for k in _POLICY_KW)


def _extract_links(page_url: str, html: str):
    """从栏目页抽取 (详情页URL, 标题) 与 (附件URL, 标题)。"""
    soup = BeautifulSoup(html, "html.parser")
    details, attaches = [], []
    for a in soup.find_all("a", href=True):
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("javascript:", "mailto:", "#", "tel:")):
            continue
        text = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        full = urljoin(page_url, href)
        host = (urlparse(full).hostname or "").lower()
        if not host.endswith("njupt.edu.cn"):
            continue
        if _DETAIL_RE.search(full):
            if _is_policy_title(text):
                details.append((full.split("#")[0], text[:80]))
        elif re.search(r"\.(pdf|docx?|xlsx?)$", full.split("?")[0], re.I):
            if _is_policy_title(text) or any(k in full for k in ("_upload",)):
                attaches.append((full, text[:80]))
    # 去重
    seen, out = set(), []
    for u, t in details:
        if u not in seen:
            seen.add(u)
            out.append((u, t))
    return out, attaches


def fetch_site(crawler, site: str, dry_run=False):
    rows = load_manifest()
    urls, names = manifest_keys(rows)
    by_url = {_manifest_key(m.get("url") or ""): m for m in rows}

    def _article_key(u: str) -> str:
        m = re.search(r"/c\d+(a\d+)/page\.htm", u or "")
        return m.group(1) if m else ""

    # 同一篇文章在不同栏目下 URL 的 c 段不同、a 段相同 → 按 a 段去重，避免重复入库
    seen_articles = {_article_key(m.get("url") or "") for m in rows if m.get("type") == "html"}
    seen_articles.discard("")
    added_pages, added_files = 0, 0

    for list_url, category, col_site in COLUMNS:
        if site and col_site != site:
            continue
        try:
            r = crawler.session.get(list_url, timeout=crawler.timeout)
            r.encoding = "utf-8"
            if r.status_code != 200:
                print(f"[list][warn] HTTP {r.status_code} {list_url}")
                continue
            html = r.text
        except Exception as exc:  # noqa: BLE001
            print(f"[list][warn] {list_url}: {type(exc).__name__} {exc}")
            continue
        details, attaches = _extract_links(list_url, html)
        print(f"[list] {list_url} -> 政策详情页 {len(details)}，附件 {len(attaches)}")
        if dry_run:
            for u, t in details:
                print("    ", t[:40], "|", u)
            continue

        # 1) 栏目页自身入库（便于标题扫描）
        if _manifest_key(list_url) not in urls:
            ok, _links = crawler._fetch_page(list_url, category, 1)
            if ok:
                added_pages += 1
                urls.add(_manifest_key(list_url))

        # 2) 详情页
        for url, title in details:
            key = _manifest_key(url)
            aid = _article_key(url)
            if aid and aid in seen_articles:
                # 同一篇文章已入库（其它栏目链接）：仍用已有页面扫描附件
                existing = next((m for m in rows if _article_key(m.get("url") or "") == aid), None)
                if existing:
                    url = existing.get("url") or url
            elif key not in urls:
                ok, _links = crawler._fetch_page(url, category, 2)
                if ok:
                    added_pages += 1
                    urls.add(key)
                    if aid:
                        seen_articles.add(aid)
                    print(f"[page] OK {title[:34]} | {url}", flush=True)
                else:
                    print(f"[page] FAIL {url}", flush=True)
                time.sleep(0.05)
            # 3) 扫描该详情页原始 HTML 里的全部附件（含 iframe/embed/脚本内嵌）
            h = hashlib.md5(url.encode("utf-8")).hexdigest()[:16]
            page_html_path = os.path.join(crawler.pages_dir, f"{h}.html")
            if os.path.exists(page_html_path):
                with open(page_html_path, "r", encoding="utf-8", errors="ignore") as f:
                    phtml = f.read()
                page_title = title
                for furl in iter_attachments(phtml, url):
                    if _manifest_key(furl) in urls or attachment_key(furl) in names:
                        continue
                    entry = download_attachment(crawler, furl, source_title=page_title,
                                                category=category)
                    if entry:
                        added_files += 1
                        urls.add(_manifest_key(furl))
                        names.add(attachment_key(furl))
                        print(f"[file] OK {entry['title'][:34]} <- {page_title[:28]}", flush=True)
                    time.sleep(0.03)

        # 4) 栏目页直接挂的附件
        for furl, title in attaches:
            if _manifest_key(furl) in urls or attachment_key(furl) in names:
                continue
            entry = download_attachment(crawler, furl, source_title=title, category=category)
            if entry:
                added_files += 1
                urls.add(_manifest_key(furl))
                names.add(attachment_key(furl))
                print(f"[file] OK {entry['title'][:34]} <- {title[:28]}", flush=True)
            time.sleep(0.03)

    if not dry_run:
        crawler._save_manifest()
        recover_doc_texts(crawler.manifest)
    print(f"[policy] 新增页面 {added_pages}，新增附件 {added_files}")
    return added_pages, added_files


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--site", default="", help="jwc / xsc / ygb（缺省全部）")
    args = ap.parse_args()
    crawler = Crawler()
    crawler.download_files = False
    crawler.delay = 0.05
    fetch_site(crawler, args.site.strip(), dry_run=args.dry_run)


if __name__ == "__main__":
    main()
