# -*- coding: utf-8 -*-
"""离线关键词补采的候选发现（方案 A）。

只做“发现”：扫描本地已抓 HTML 的链接图，按关键词/站点/排除词找候选页面与附件；
不做任何联网请求。抓取由 scripts/crawl_keywords.py 负责。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections import defaultdict
from urllib.parse import unquote, urldefrag, urljoin, urlparse

import config

try:
    from bs4 import BeautifulSoup
except Exception:  # pragma: no cover
    BeautifulSoup = None

PROFILES_PATH = os.path.join(config.DATA_DIR if hasattr(config, "DATA_DIR") else "data",
                             "crawl", "profiles.json")
MANIFEST = os.path.join(config.RAW_DIR, "manifest.jsonl")
PAGES_DIR = os.path.join(config.RAW_DIR, "pages")

POLICY_HOSTS = {
    "gzzd.njupt.edu.cn", "xxgk.njupt.edu.cn", "jwc.njupt.edu.cn", "lib.njupt.edu.cn",
    "xsc.njupt.edu.cn", "yzb.njupt.edu.cn", "zs.njupt.edu.cn", "cwc.njupt.edu.cn",
    "dag.njupt.edu.cn", "bwc.njupt.edu.cn", "hqc.njupt.edu.cn", "exchange.njupt.edu.cn",
    "yjs.njupt.edu.cn", "ygb.njupt.edu.cn", "overseas.njupt.edu.cn", "admission.njupt.edu.cn",
    "pg.njupt.edu.cn", "pgzx.njupt.edu.cn", "xkb.njupt.edu.cn", "jijin.njupt.edu.cn",
}
NEWS_HOSTS = {"news.njupt.edu.cn", "xw.njupt.edu.cn"}
FILE_HINTS = ("名单", "汇总", "统计", "方案", "办法", "通知", "细则", "章程", "计划",
              "规定", "报告", "公示", "一览表", "简章", "说明", "指南")
_SKIP_EXT = (".css", ".js", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".svg",
             ".woff", ".woff2", ".ttf", ".eot", ".mp4", ".mp3", ".zip", ".rar",
             ".7z", ".exe", ".apk")

# 审计主题 -> 主题包（用于推荐关键词）
TOPIC_PROFILE = (
    ("转专业", "transfer"), ("学籍", "transfer"), ("奖学金", "aid"), ("助学金", "aid"),
    ("综合素质", "aid"), ("学生手册", "aid"), ("研究生奖助", "aid"), ("各学院人数", "colleges"),
    ("就业", "employment"), ("招生", "admission"), ("学费", "admission"),
    ("信息公开", "disclosure"), ("实验", "labs"), ("宿舍", "campus_life"),
    ("食堂", "campus_life"), ("校车", "campus_life"), ("校医院", "campus_life"),
    ("国际", "international"), ("交换", "international"), ("推免", "tuimian"),
    ("保研", "tuimian"),
)


def profiles_path() -> str:
    base = getattr(config, "DATA_DIR", None)
    if base:
        return os.path.join(str(base), "crawl", "profiles.json")
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "data", "crawl", "profiles.json")


def load_profiles(path: str | None = None) -> list[dict]:
    p = path or profiles_path()
    if not os.path.exists(p):
        return []
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return []
    if isinstance(data, dict):
        return data.get("profiles") or []
    return data if isinstance(data, list) else []


def get_profile(pid: str) -> dict | None:
    for p in load_profiles():
        if p.get("id") == pid:
            return p
    return None


def resolve_selection(profile_ids: list[str] | None, keywords: list[str] | None,
                      hosts: list[str] | None = None) -> dict:
    """把界面选择（主题包 + 自定义词 + 站点）折算成采集计划参数。"""
    profiles = load_profiles()
    by_id = {p.get("id"): p for p in profiles}
    picked = [by_id[i] for i in (profile_ids or []) if i in by_id]
    kws: list[dict] = []
    seen = set()
    for p in picked:
        for kw in p.get("keywords") or []:
            kw = str(kw).strip()
            if kw and kw not in seen:
                seen.add(kw)
                kws.append({"keyword": kw, "profile_id": p.get("id") or "",
                            "profile_name": p.get("name") or ""})
    for kw in keywords or []:
        kw = str(kw).strip()
        if kw and kw not in seen:
            seen.add(kw)
            kws.append({"keyword": kw, "profile_id": "custom", "profile_name": "自定义"})
    hs: list[str] = []
    for h in (hosts or []):
        h = str(h).strip().lower()
        if h and h not in hs:
            hs.append(h)
    if not hs:
        for p in picked:
            for h in p.get("hosts") or []:
                if h not in hs:
                    hs.append(h)
    if not hs:
        hs = ["njupt.edu.cn"]
    seeds: list[str] = []
    excludes: list[str] = []
    for p in picked:
        for u in p.get("seed_urls") or []:
            if u not in seeds:
                seeds.append(u)
        for x in p.get("exclude") or []:
            if x not in excludes:
                excludes.append(x)
    max_pages = max([int(p.get("max_pages") or 120) for p in picked] or [120])
    max_depth = max([int(p.get("max_depth") or 2) for p in picked] or [2])
    download_files = any(bool(p.get("download_files", True)) for p in picked) if picked else True
    return {"keywords": kws, "hosts": hs, "seeds": seeds, "excludes": excludes,
            "max_pages": max_pages, "max_depth": max_depth,
            "download_files": download_files, "profiles": [p.get("id") for p in picked]}


def host_allowed(url: str, hosts: list[str] | None) -> bool:
    """URL 是否在官方限域 + 用户站点选择内（支持 *.njupt.edu.cn 通配）。"""
    host = (urlparse(url).hostname or "").lower()
    if not host:
        return False
    if not any(host == d or host.endswith("." + d) for d in config.ALLOWED_DOMAINS):
        return False
    if not hosts:
        return True
    for h in hosts:
        h = h.lower().lstrip(".")
        if h.startswith("*."):
            if host.endswith(h[1:]):
                return True
        elif host == h or host.endswith("." + h):
            return True
    return False


def _md5u(u: str) -> str:
    return hashlib.md5(u.encode("utf-8")).hexdigest()[:16]


_ALIAS_PATH_RE = re.compile(r"/_t\d+/")


def canonical_url(u: str) -> str:
    """规范 URL：去掉站群模板别名段 /_tNN/。"""
    return _ALIAS_PATH_RE.sub("/", (u or "").strip())


def _url_key(u: str) -> str:
    """去重键：协议统一 + 去尾斜杠 + 去 /_tNN/ 别名段（同一页两种地址只算一条）。"""
    return canonical_url(u).replace("https://", "http://").rstrip("/")


def _host(u: str) -> str:
    return (urlparse(u).netloc or "").lower()


def _is_policy_url(u: str) -> bool:
    return _host(u) in POLICY_HOSTS


def _is_news_url(u: str) -> bool:
    h = _host(u)
    if h in NEWS_HOSTS:
        return True
    return bool(re.search(r"/20\d{2}/\d{4}/c\d+a\d+/page\.(htm|html|psp)$", urlparse(u).path))


def _load_manifest() -> list[dict]:
    rows = []
    if os.path.exists(MANIFEST):
        with open(MANIFEST, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except Exception:
                        pass
    return rows


def _excluded(text: str, excludes: list[str]) -> bool:
    return any(x and x in text for x in (excludes or []))


def _link_index_path() -> str:
    return os.path.join(str(config.DATA_DIR), "crawl", "link_index.json")


def _link_index_key() -> str:
    try:
        mt = os.stat(MANIFEST).st_mtime_ns
    except OSError:
        mt = 0
    cnt = len([n for n in os.listdir(PAGES_DIR) if n.endswith(".html")]) \
        if os.path.isdir(PAGES_DIR) else 0
    return f"{mt}:{cnt}"


def _build_link_index() -> dict:
    """解析本地 HTML 的链接图并落缓存（键=manifest mtime+页面数），避免每次预览都重解析。"""
    entries = _load_manifest()
    url_by_hash = {_md5u(e.get("url", "")): e.get("url", "") for e in entries if e.get("url")}
    links: list[list[str]] = []
    html_files = [n for n in os.listdir(PAGES_DIR) if n.endswith(".html")] \
        if os.path.isdir(PAGES_DIR) else []
    for fn in sorted(html_files):
        base = url_by_hash.get(fn[:-5])
        if not base or BeautifulSoup is None:
            continue
        try:
            with open(os.path.join(PAGES_DIR, fn), "r", encoding="utf-8",
                      errors="ignore") as f:
                html = f.read()
        except OSError:
            continue
        soup = BeautifulSoup(html, "html.parser")
        for a in soup.find_all("a", href=True):
            href = (a.get("href") or "").strip()
            if not href or href.lower().startswith(("javascript:", "mailto:", "#", "tel:")):
                continue
            label = " ".join((a.get_text(" ", strip=True) or "").split())
            probe = f"{label} {a.get('title') or ''}"
            full = urldefrag(urljoin(base, href))[0]
            p = urlparse(full)
            if p.scheme not in ("http", "https"):
                continue
            links.append([full, probe[:160], base])
    data = {"key": _link_index_key(), "url_by_hash": url_by_hash, "links": links}
    try:
        os.makedirs(os.path.dirname(_link_index_path()), exist_ok=True)
        with open(_link_index_path(), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    except OSError:
        pass
    return data


def _load_link_index() -> dict:
    path = _link_index_path()
    key = _link_index_key()
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if data.get("key") == key:
                return data
        except Exception:
            pass
    return _build_link_index()


def discover_pages(keywords: list[str], hosts: list[str] | None = None,
                   excludes: list[str] | None = None,
                   only_new: bool = True, scan_limit: int = 4000) -> dict:
    """扫描本地 HTML 链接图，返回页面/附件候选（不联网，带本地缓存）。"""
    if BeautifulSoup is None:
        return {"pages": [], "files": [], "by_keyword": {}, "scanned_pages": 0,
                "error": "bs4 unavailable"}
    idx = _load_link_index()
    url_by_hash = idx.get("url_by_hash") or {}
    existing = {_url_key(u) for u in url_by_hash.values() if u}
    links = idx.get("links") or []
    dl_exts = tuple(config.DOWNLOAD_EXTS)
    kw_list = [k for k in keywords if k]

    page_cands: dict[str, dict] = {}
    file_cands: dict[str, dict] = {}
    kw_stat = defaultdict(lambda: {"page": 0, "file": 0, "existing": 0})
    for full, probe, base in links:
        if not host_allowed(full, hosts) or _excluded(probe, excludes):
            continue
        ext = os.path.splitext(urlparse(full).path)[1].lower()
        if ext in _SKIP_EXT:
            continue
        hits = [k for k in kw_list if k in probe]
        if not hits and "%" in full:
            dec = unquote(full)
            hits = [k for k in kw_list if k in dec]
        if ext in dl_exts:
            kind, target = "file", file_cands
            if not hits:
                continue
        else:
            kind, target = "page", page_cands
            if not hits:
                continue
        k = _url_key(full)
        rec = target.get(k)
        if rec is None:
            rec = target[k] = {
                "url": full, "kind": kind, "hits": set(), "anchor": probe.split(" ")[0][:80],
                "source": base, "source_host": _host(base),
                "existing": k in existing,
            }
        rec["hits"].update(hits)
    for kind, target in (("page", page_cands), ("file", file_cands)):
        for rec in target.values():
            for kw in rec["hits"]:
                kw_stat[kw][kind] += 1
                if rec["existing"]:
                    kw_stat[kw]["existing"] += 1

    def score(r: dict) -> int:
        s = len(r["hits"]) * 10
        if _is_policy_url(r["url"]):
            s += 6
        if r["kind"] == "file":
            s += 4
        if _is_news_url(r["url"]):
            s -= 3
        return s

    pages = [r for r in page_cands.values() if not (only_new and r["existing"])]
    files = [r for r in file_cands.values() if not (only_new and r["existing"])]
    for r in pages + files:
        r["hits"] = sorted(r["hits"])
        r["score"] = score(r)
    pages.sort(key=lambda r: r["score"], reverse=True)
    files.sort(key=lambda r: r["score"], reverse=True)
    scanned = len({x[2] for x in links})
    return {"pages": pages, "files": files,
            "by_keyword": {k: dict(v) for k, v in kw_stat.items()},
            "scanned_pages": scanned}


def build_plan(profile_ids: list[str] | None = None, keywords: list[str] | None = None,
               hosts: list[str] | None = None, max_pages: int | None = None,
               max_depth: int | None = None, download_files: bool | None = None,
               force: bool = False, preview_limit: int = 50) -> dict:
    """生成采集计划（只读本地；供 API 预览与脚本执行共用）。"""
    sel = resolve_selection(profile_ids, keywords, hosts)
    kws = [k["keyword"] for k in sel["keywords"]]
    if not kws:
        return {"error": "未选择主题包或输入关键词", "keywords": [], "candidates": {"pages": [], "files": []}}
    found = discover_pages(kws, sel["hosts"], sel["excludes"], only_new=not force)
    pages = found["pages"]
    files = found["files"]

    existing = {_url_key(e.get("url", "")) for e in _load_manifest()}
    seed_cands = []
    for u in sel["seeds"]:
        if not host_allowed(u, sel["hosts"]):
            continue
        if (not force) and _url_key(u) in existing:
            continue
        seed_cands.append({"url": u, "kind": "page", "hits": ["seed"], "anchor": "主题包种子",
                           "source": "profile", "source_host": _host(u),
                           "existing": False, "score": 100})
    pages = seed_cands + pages
    mp = int(max_pages or sel["max_pages"] or 120)
    md = int(max_depth if max_depth is not None else (sel["max_depth"] or 2))
    dl = bool(download_files if download_files is not None else sel["download_files"])
    plan = {
        "profiles": sel["profiles"],
        "keywords": sel["keywords"],
        "hosts": sel["hosts"],
        "excludes": sel["excludes"],
        "seeds": sel["seeds"],
        "max_pages": mp,
        "max_depth": md,
        "download_files": dl,
        "force": bool(force),
        "stats": {
            "scanned_pages": found["scanned_pages"],
            "page_candidates": len(pages),
            "file_candidates": len(files),
            "selected_pages": min(mp, len(pages)),
            "selected_files": min(len(files), 80) if dl else 0,
            "by_keyword": found["by_keyword"],
        },
        "candidates": {
            "pages": pages[:max(preview_limit, 200)],
            "files": files[:max(preview_limit, 100)],
        },
        "preview": {"pages": pages[:preview_limit], "files": files[:preview_limit]},
    }
    return plan


def recommended_keywords() -> dict:
    """根据最新语料审计的未达标主题生成推荐关键词。"""
    import glob
    profiles = load_profiles()
    by_id = {p.get("id"): p for p in profiles}
    files = sorted(glob.glob(os.path.join(config.REPORT_DIR, "corpus_audit_*.json")))
    gap_topics: list[dict] = []
    if files:
        try:
            with open(files[-1], "r", encoding="utf-8") as f:
                audit = json.load(f)
            for t in audit.get("coverage_matrix") or []:
                if str(t.get("status", "")).upper() != "OK":
                    gap_topics.append({"topic": t.get("topic"), "status": t.get("status"),
                                       "chunks": t.get("chunks")})
        except Exception:
            gap_topics = []
    rec_profiles = []
    for t in gap_topics:
        pid = ""
        for key, p in TOPIC_PROFILE:
            if key in str(t.get("topic") or ""):
                pid = p
                break
        if pid and pid in by_id and pid not in [x["profile_id"] for x in rec_profiles]:
            rec_profiles.append({"profile_id": pid, "profile_name": by_id[pid].get("name"),
                                 "topic": t.get("topic"), "status": t.get("status")})
    rec = []
    for rp in rec_profiles:
        p = by_id[rp["profile_id"]]
        for kw in (p.get("keywords") or [])[:3]:
            rec.append({"keyword": kw, "profile_id": rp["profile_id"],
                        "profile_name": rp.get("profile_name"), "reason": f"主题「{rp['topic']}」未达标"})
    return {"recommended": rec[:12], "gap_topics": gap_topics,
            "audit_file": files[-1] if files else None}
