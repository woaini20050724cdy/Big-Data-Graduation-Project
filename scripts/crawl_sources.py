# -*- coding: utf-8 -*-
"""多源采集统一入口（REQ-10/11/15）。

按 ``config.SOURCE_SITES`` 分层采集：L1 学校官网（默认启用）> L2 省考试院 >
L3 阳光高考 > L4 新职业网（外部源默认关闭，需 --site 显式指定或 enabled=True）。

合规与稳健性：
- robots.txt 检查：外部源种子被 Disallow 时整站跳过并记录；
- 限速：外部源 delay ≥ 1.0s（站点配置与下限取大）；
- 配额：外部源单站 ≤ 20 页；每站写配额日志 dev/logs/crawl_quota.jsonl；
- 失败隔离：单站异常不影响其他站点；
- 断点续采：manifest 中该域已抓 URL 自动跳过；
- L2—L4 适配：按站点 link_keywords 优先展开相关链接（适配器即关键词过滤）。

用法::

    python scripts/crawl_sources.py                    # 采集所有 enabled 站点（默认仅 L1）
    python scripts/crawl_sources.py --site jseea.cn    # 显式采集某外部源（受 robots/限速/配额约束）
    python scripts/crawl_sources.py --site all --max-pages 10
    python scripts/crawl_sources.py --dry-run          # 只打印计划，不抓取
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

import config  # noqa: E402
from src.crawler import Crawler, _manifest_key  # noqa: E402

EXTERNAL_DELAY_FLOOR = 1.0   # 外部源礼貌限速下限（秒）
EXTERNAL_PAGE_CAP = 20       # 外部源单站页数上限
QUOTA_LOG = os.path.join(config.LOG_DIR, "crawl_quota.jsonl")


class SiteCrawler(Crawler):
    """站点适配器：按 link_keywords 优先展开相关链接（L2—L4 通用适配）。"""

    def __init__(self, site: dict, **kw):
        super().__init__(**kw)
        self.site = site
        self.keywords = site.get("link_keywords") or []

    def _fetch_page(self, url, category, depth):
        ok, links = super()._fetch_page(url, category, depth)
        if ok and self.keywords:
            # 命中站点关键词的链接排前（BFS 队列先进先出 → 优先深入相关栏目）
            links.sort(key=lambda u: 0 if any(k in u for k in self.keywords) else 1)
        return ok, links


def _robots_allowed(site: dict, seeds: list, timeout: int) -> tuple[bool, str]:
    """外部源 robots 检查；L1 校内源沿用既有采集策略不做 robots 拦截。"""
    if site["level"] == "L1":
        return True, "L1 校内源"
    root = seeds[0][0] if seeds else f"https://{site['domain']}/"
    parsed = urlparse(root)
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    rp = RobotFileParser()
    rp.set_url(robots_url)
    try:
        import requests
        r = requests.get(robots_url, timeout=timeout,
                         headers={"User-Agent": "RAG-Course-Project"}, verify=False)
        if r.status_code == 200:
            rp.parse(r.text.splitlines())
        else:
            return True, f"robots.txt HTTP {r.status_code}（视为无限制）"
    except Exception as exc:  # noqa: BLE001
        return True, f"robots.txt 不可达（{type(exc).__name__}，视为无限制）"
    ua = "RAG-Course-Project"
    blocked = [u for u, _ in seeds if not rp.can_fetch(ua, u)]
    if blocked:
        return False, f"robots Disallow: {blocked}"
    return True, "robots 允许"


def _manifest_urls_for_domain(domain: str) -> set:
    """断点续采：读取 manifest 中该域已抓 URL（归一化键）。"""
    out = set()
    path = os.path.join(config.RAW_DIR, "manifest.jsonl")
    if not os.path.exists(path):
        return out
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            try:
                e = json.loads(line)
            except Exception:
                continue
            host = (urlparse(e.get("url") or "").hostname or "").lower()
            if host == domain or host.endswith("." + domain):
                out.add(_manifest_key(e.get("url", "")))
    return out


def _quota_log(entry: dict):
    os.makedirs(config.LOG_DIR, exist_ok=True)
    with open(QUOTA_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def crawl_site(site: dict, max_pages: int | None, dry_run: bool, resume: bool) -> dict:
    domain = site["domain"]
    external = site["level"] != "L1"
    delay = max(site.get("delay", config.CRAWL_DELAY),
                EXTERNAL_DELAY_FLOOR if external else 0.0)
    cap = min(site.get("max_pages", config.CRAWL_MAX_PAGES),
              EXTERNAL_PAGE_CAP if external else 10**9)
    if max_pages:
        cap = min(cap, max_pages)
    seeds = site.get("seeds") or []
    entry = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "site": domain,
             "level": site["level"], "delay_s": delay, "page_cap": cap,
             "fetched": 0, "status": "ok", "note": ""}

    allowed, note = _robots_allowed(site, seeds, config.CRAWL_TIMEOUT)
    entry["note"] = note
    if not allowed:
        entry["status"] = "skipped_robots"
        print(f"[{domain}] 跳过：{note}")
        _quota_log(entry)
        return entry

    print(f"[{domain}] {site['name']}（{site['level']}）计划 ≤{cap} 页，delay={delay}s；{note}")
    if dry_run:
        entry["status"] = "dry_run"
        _quota_log(entry)
        return entry

    try:
        c = SiteCrawler(site, delay=delay, allowed_domains=(domain,))
        if resume:
            done_urls = _manifest_urls_for_domain(domain)
            c.visited |= done_urls
            print(f"[{domain}] 断点续采：跳过已抓 {len(done_urls)} 条")
        n = c.crawl(seeds, max_pages=cap, max_depth=1 if external else config.CRAWL_MAX_DEPTH,
                    max_pages_per_site=cap,
                    progress=lambda d, t, u: print(f"  [{d}/{t}] {u}"))
        entry["fetched"] = n
        entry["files_downloaded"] = c.files_downloaded
        print(f"[{domain}] 完成：{n} 页，附件 {c.files_downloaded} 个")
    except Exception as exc:  # noqa: BLE001
        # 失败隔离：单站异常不中断其他站点
        entry["status"] = "error"
        entry["note"] = f"{type(exc).__name__}: {str(exc)[:160]}"
        print(f"[{domain}] 失败（已隔离）：{entry['note']}")
    _quota_log(entry)
    return entry


def main() -> int:
    ap = argparse.ArgumentParser(description="多源采集统一入口（SOURCE_SITES）")
    ap.add_argument("--site", default="enabled",
                    help="域名（如 jseea.cn）/ all / enabled（默认）")
    ap.add_argument("--max-pages", type=int, default=None, help="每站页数上限（外部源仍 ≤20）")
    ap.add_argument("--dry-run", action="store_true", help="只打印采集计划")
    ap.add_argument("--no-resume", action="store_true", help="不做断点续采（重抓已抓 URL）")
    args = ap.parse_args()

    sites = config.SOURCE_SITES
    if args.site == "enabled":
        sites = [s for s in sites if s.get("enabled")]
    elif args.site != "all":
        sites = [s for s in sites if s["domain"] == args.site]
        if not sites:
            print(f"未知站点：{args.site}；可选：{[s['domain'] for s in config.SOURCE_SITES]}")
            return 2

    results = []
    for s in sites:
        results.append(crawl_site(s, args.max_pages, args.dry_run, not args.no_resume))
    ok = sum(1 for r in results if r["status"] in ("ok", "dry_run"))
    print(f"\n===== 采集汇总：{ok}/{len(results)} 站成功，"
          f"共 {sum(r['fetched'] for r in results)} 页；配额日志 {QUOTA_LOG} =====")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())