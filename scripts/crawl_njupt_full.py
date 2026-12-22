# -*- coding: utf-8 -*-
"""南邮公开资料全站补充采集（可选附加功能，不影响 GUI/引擎核心）。

特点：
- 复用 src.crawler.Crawler（BFS、限域、限深、限页、礼貌延时、附件下载）；
- 多站点种子 + 从主页「机构设置/院系设置/招生/图书馆/信息公开」等栏目自动发现子域；
- 单页失败跳过并记录；每 25 页打印进度；磁盘 < 5GB 或超时自动停止；
- 结束后与「旧数据基线」(data/raw/manifest_baseline.jsonl) 按 URL 归一化合并去重，
  新抓取条目优先，写回 data/raw/manifest.jsonl（绝不丢历史数据）。

用法：
    python scripts/crawl_njupt_full.py                     # 正式采集
    python scripts/crawl_njupt_full.py --probe-only        # 只探测种子可达性
    python scripts/crawl_njupt_full.py --max-pages 50      # 小规模试跑
"""
import os
import re
import sys
import json
import time
import shutil
import argparse
from collections import Counter
from urllib.parse import urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "vendor"))

import config  # noqa: E402
from src.crawler import Crawler, decode_bytes  # noqa: E402

try:
    import requests
    requests.packages.urllib3.disable_warnings()
except Exception:  # pragma: no cover
    pass
from bs4 import BeautifulSoup  # noqa: E402

# ---------------- 采集参数 ----------------
MAX_PAGES = 1500
MAX_DEPTH = 3
MAX_PAGES_PER_SITE = 120
DELAY = 0.3
TIMEOUT = 15
MAX_FILES = 300
MAX_FILES_PER_PAGE = 8
MAX_PDF_MB = 30
MIN_FREE_GB = 5.0
MAX_SECONDS = 95 * 60          # 兜底时长上限（避免无人值守时无限运行）
PROGRESS_EVERY = 25

MANIFEST = os.path.join(config.RAW_DIR, "manifest.jsonl")
BASELINE = os.path.join(config.RAW_DIR, "manifest_baseline.jsonl")
REPORT_DIR = config.REPORT_DIR
RUN_JSON = os.path.join(REPORT_DIR, "crawl_run.json")

# 站点 -> 类别（种子与自动发现共用）
HOST_CATEGORY = {
    "www": "学校主页", "xxgk": "学校概况", "jwc": "本科教学", "pg": "本科教学",
    "zs": "招生", "yzb": "招生", "lib": "图书馆", "xsc": "学生事务",
    "gzzd": "办事指南", "ygb": "研究生", "yjs": "研究生", "yzgl": "研究生",
    "yzbm": "研究生", "tw": "团委", "youth": "团委", "job": "就业",
    "nic": "网络信息", "iam": "信息化", "ic": "信息化", "hqc": "后勤保障",
    "bwc": "安全保卫", "dag": "档案馆", "xyh": "校友", "gjjl": "国际交流",
    "exchange": "国际交流", "tyb": "体育", "xyy": "校医院", "news": "新闻",
    "xxb": "校办", "xcb": "宣传", "gonghui": "工会", "kxjsc": "科研",
    "rcc": "科研", "zbb": "招标", "llxx": "理论学习", "campus": "校园服务",
    "xq80": "校庆", "bysj": "毕业设计", "ltxzgc": "离退休", "rwb": "人武部",
    "jwglxt": "教务系统", "cs": "院系", "eoe": "院系", "eci": "院系",
    "scie": "院系", "ai": "院系", "iot": "院系", "cm": "院系", "edu": "院系",
    "marxism": "院系", "wlc": "院系", "nylwqam": "院系", "njupt": "学校主页",
    # 自动发现的子域
    "admission": "招生", "overseas": "国际交流", "lxy": "院系", "chem": "院系",
    "jjxy": "院系", "jjy": "院系", "ciot": "院系", "sps": "院系", "fld": "院系",
    "coa": "院系", "dice": "院系", "ips": "院系", "bc": "院系", "gjs": "国际交流",
    "xkb": "学科建设", "jijin": "基金会", "qks": "期刊", "skc": "社科",
    "pgzx": "本科教学", "mail": "邮件系统", "i": "信息化", "simp": "信息化",
    "swwgh": "工会", "ladzz": "党建",
}

# 显式种子（任务给定 20 个 + 依据探测补充的可达站点）
EXPLICIT_SEEDS = [
    ("https://www.njupt.edu.cn/", "学校主页"),
    ("https://xxgk.njupt.edu.cn/", "学校概况"),
    ("https://jwc.njupt.edu.cn/", "本科教学"),
    ("https://pg.njupt.edu.cn/", "本科教学"),
    ("https://zs.njupt.edu.cn/", "招生"),
    ("https://yzb.njupt.edu.cn/", "招生"),
    ("https://lib.njupt.edu.cn/", "图书馆"),
    ("https://xsc.njupt.edu.cn/", "学生事务"),
    ("https://gzzd.njupt.edu.cn/", "办事指南"),
    ("https://ygb.njupt.edu.cn/", "研究生"),
    ("https://tw.njupt.edu.cn/", "团委"),
    ("https://job.njupt.edu.cn/", "就业"),
    ("https://nic.njupt.edu.cn/", "网络信息"),
    ("https://hqc.njupt.edu.cn/", "后勤保障"),
    ("https://bwc.njupt.edu.cn/", "安全保卫"),
    ("https://dag.njupt.edu.cn/", "档案馆"),
    ("https://xyh.njupt.edu.cn/", "校友"),
    ("https://gjjl.njupt.edu.cn/", "国际交流"),
    ("https://tyb.njupt.edu.cn/", "体育"),
    ("https://xyy.njupt.edu.cn/", "校医院"),
    # ---- 探测确认可达的补充站点 ----
    ("https://news.njupt.edu.cn/", "新闻"),
    ("https://yjs.njupt.edu.cn/", "研究生"),
    ("https://iam.njupt.edu.cn/", "信息化"),
    ("https://ic.njupt.edu.cn/", "信息化"),
    ("https://xxb.njupt.edu.cn/", "校办"),
    ("https://xcb.njupt.edu.cn/", "宣传"),
    ("https://youth.njupt.edu.cn/", "团委"),
    ("https://gonghui.njupt.edu.cn/", "工会"),
    ("https://exchange.njupt.edu.cn/", "国际交流"),
    ("https://kxjsc.njupt.edu.cn/", "科研"),
    ("https://rcc.njupt.edu.cn/", "科研"),
    ("https://zbb.njupt.edu.cn/", "招标"),
    ("https://llxx.njupt.edu.cn/", "理论学习"),
    ("https://campus.njupt.edu.cn/", "校园服务"),
    ("https://xq80.njupt.edu.cn/", "校庆"),
    ("https://bysj.njupt.edu.cn/", "毕业设计"),
    ("https://ltxzgc.njupt.edu.cn/", "离退休"),
    ("https://rwb.njupt.edu.cn/", "人武部"),
    ("https://yzgl.njupt.edu.cn/", "研究生"),
    ("https://yzbm.njupt.edu.cn/", "研究生"),
    ("https://jwglxt.njupt.edu.cn/", "教务系统"),
    # ---- 学院/院系 ----
    ("https://cs.njupt.edu.cn/", "院系"),
    ("https://eoe.njupt.edu.cn/", "院系"),
    ("https://eci.njupt.edu.cn/", "院系"),
    ("https://scie.njupt.edu.cn/", "院系"),
    ("https://ai.njupt.edu.cn/", "院系"),
    ("https://iot.njupt.edu.cn/", "院系"),
    ("https://cm.njupt.edu.cn/", "院系"),
    ("https://edu.njupt.edu.cn/", "院系"),
    ("https://marxism.njupt.edu.cn/", "院系"),
    ("https://wlc.njupt.edu.cn/", "院系"),
    ("https://nylwqam.njupt.edu.cn/", "院系"),
]

# 主页里可作为「子域发现入口」的栏目名
NAV_HINTS = ("机构设置", "院系设置", "学院设置", "部门设置", "组织机构", "院部设置",
             "招生", "图书馆", "信息公开", "公共服务", "常用链接")


def url_key(url: str) -> str:
    return (url or "").strip().replace("https://", "http://").rstrip("/")


def free_gb(path=config.DATA_DIR) -> float:
    try:
        return shutil.disk_usage(path).free / (1024 ** 3)
    except Exception:
        return 999.0


def load_jsonl(path):
    items = []
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    items.append(json.loads(line))
                except Exception:
                    pass
    return items


def host_of(url: str) -> str:
    return (urlparse(url).netloc or "").lower()


def new_session():
    s = requests.Session()
    s.headers.update({
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/120.0 Safari/537.36 RAG-Course-Project"),
        "Accept-Language": "zh-CN,zh;q=0.9",
    })
    s.verify = False
    return s


def probe_site(session, url, timeout=8):
    """探测站点是否可达，返回 (可用URL, 说明)。不可用时尝试 http/https 互换。"""
    parsed = urlparse(url)
    alt = url.replace("https://", "http://", 1) if parsed.scheme == "https" else url.replace("http://", "https://", 1)
    last = "unknown"
    for u in (url, alt):
        try:
            r = session.get(u, timeout=timeout, allow_redirects=True)
            if r.status_code == 200:
                return u, f"HTTP 200, {len(r.content)}B"
            last = f"HTTP {r.status_code}"
        except Exception as e:
            last = f"{type(e).__name__}: {str(e)[:80]}"
    return None, last


def discover_hosts(session, log):
    """从主页及「机构设置/院系设置」等栏目页发现 njupt 子域，返回 {host: category}。"""
    found = {}
    entry = "https://www.njupt.edu.cn/"
    try:
        r = session.get(entry, timeout=TIMEOUT)
        if r.status_code != 200:
            log(f"[discover] 主页不可达: HTTP {r.status_code}")
            return found
        html = decode_bytes(r.content)
    except Exception as e:
        log(f"[discover] 主页抓取失败: {type(e).__name__}: {e}")
        return found

    soup = BeautifulSoup(html, "html.parser")
    nav_pages = []
    for a in soup.find_all("a", href=True):
        text = (a.get_text(" ", strip=True) or "")[:30]
        href = a["href"]
        p = urlparse(href)
        if p.netloc and p.netloc.endswith(".njupt.edu.cn"):
            found.setdefault(p.netloc.lower(), "其他")
        if any(h in text for h in NAV_HINTS):
            if href.lower().startswith(("http", "/")) and len(nav_pages) < 8:
                nav_pages.append(href if href.startswith("http") else entry.rstrip("/") + "/" + href.lstrip("/"))

    # 访问「机构设置/院系设置」等栏目页，收集其指向的子域
    for np_url in nav_pages:
        try:
            r = session.get(np_url, timeout=TIMEOUT)
            if r.status_code != 200:
                continue
            sub = BeautifulSoup(decode_bytes(r.content), "html.parser")
            for a in sub.find_all("a", href=True):
                p = urlparse(a["href"])
                if p.netloc and (p.netloc.endswith(".njupt.edu.cn") or p.netloc == "njupt.edu.cn"):
                    found.setdefault(p.netloc.lower(), "其他")
        except Exception:
            continue
    log(f"[discover] 从主页/栏目页发现子域 {len(found)} 个: {sorted(found)}")
    return found


def build_seeds(session, log):
    """探测显式种子 + 自动发现子域，返回 (可用种子列表, 种子探测明细)。"""
    seeds, probes = [], []
    seen = set()

    def add(url, cat, source):
        h = host_of(url)
        if not h or h in seen:
            return
        ok_url, info = probe_site(session, url)
        probes.append({"url": url, "category": cat, "source": source,
                       "ok": bool(ok_url), "detail": info, "final_url": ok_url})
        if ok_url:
            seen.add(h)
            seeds.append((ok_url, cat))
            log(f"[seed] OK   {ok_url:<40} {cat:<8} {info}")
        else:
            log(f"[seed] SKIP {url:<40} {cat:<8} {info}")

    for url, cat in EXPLICIT_SEEDS:
        add(url, cat, "explicit")

    discovered = discover_hosts(session, log)
    extra = []
    for host, _ in discovered.items():
        short = host.split(".")[0]
        if host in ("www.njupt.edu.cn",):
            continue
        if any(host == host_of(u) for u, _ in seeds):
            continue
        cat = HOST_CATEGORY.get(short, "院系" if "xy" in short or short in ("cs", "eoe", "eci", "scie", "ai", "iot", "cm", "edu", "marxism", "wlc") else "其他")
        extra.append((f"https://{host}/", cat))
    extra.sort()
    for url, cat in extra[:40]:
        add(url, cat, "discovered")

    log(f"[seed] 可用种子 {len(seeds)} 个，跳过 {len([p for p in probes if not p['ok']])} 个")
    return seeds, probes


class RecordingCrawler(Crawler):
    """在 Crawler 基础上记录抓取失败（异常/非 200），供覆盖报告使用。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.failures = []
        self._orig_get = self.session.get

        def _get(url, **kw):
            try:
                r = self._orig_get(url, **kw)
            except Exception as e:
                self.failures.append({"url": url, "reason": f"{type(e).__name__}: {str(e)[:100]}"})
                raise
            if r.status_code != 200:
                self.failures.append({"url": url, "reason": f"HTTP {r.status_code}"})
            return r

        self.session.get = _get


def merge_manifests(baseline, crawled):
    """按 URL 归一化合并：保留双方，新抓取条目优先；只保留文件真实存在的条目。"""
    merged = {}
    for e in baseline:
        k = url_key(e.get("url", ""))
        if k:
            merged.setdefault(k, e)
    new_cnt = 0
    for e in crawled:
        k = url_key(e.get("url", ""))
        if not k:
            continue
        if k not in merged:
            new_cnt += 1
        merged[k] = e
    kept, dropped = [], 0
    for e in merged.values():
        f = e.get("file") or ""
        p = os.path.join(config.RAW_DIR, f)
        if f and os.path.exists(p) and os.path.getsize(p) > 0:
            kept.append(e)
        else:
            dropped += 1
    kept.sort(key=lambda x: (str(x.get("category", "")), str(x.get("url", ""))))
    return kept, new_cnt, dropped


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-pages", type=int, default=MAX_PAGES)
    ap.add_argument("--max-depth", type=int, default=MAX_DEPTH)
    ap.add_argument("--max-pages-per-site", type=int, default=MAX_PAGES_PER_SITE)
    ap.add_argument("--delay", type=float, default=DELAY)
    ap.add_argument("--probe-only", action="store_true", help="只探测种子可达性后退出")
    ap.add_argument("--no-merge", action="store_true", help="只抓取，不合并 manifest")
    args = ap.parse_args()

    os.makedirs(REPORT_DIR, exist_ok=True)
    session = new_session()
    t_start = time.monotonic()
    started_at = time.strftime("%Y-%m-%d %H:%M:%S")
    disk_before = free_gb()

    print(f"[crawl] 开始 {started_at} 磁盘剩余 {disk_before:.1f}GB 目标页数 {args.max_pages}", flush=True)
    seeds, probes = build_seeds(session, print)
    if args.probe_only:
        print(json.dumps(probes, ensure_ascii=False, indent=1))
        return 0

    crawler = RecordingCrawler(raw_dir=config.RAW_DIR, delay=args.delay, timeout=TIMEOUT)
    crawler.max_files = MAX_FILES
    crawler.max_files_per_page = MAX_FILES_PER_PAGE
    crawler.max_pdf_bytes = MAX_PDF_MB * 1024 * 1024
    crawler.download_files = True

    state = {"stop_reason": None, "pages": 0}
    t0 = time.monotonic()

    def progress(done, total, url):
        state["pages"] = done
        if done % PROGRESS_EVERY == 0 or done == 1:
            el = time.monotonic() - t0
            print(f"[crawl] {el/60:5.1f}min 页面 {done}/{total} 附件 {crawler.files_downloaded} "
                  f"磁盘 {free_gb():.1f}GB 当前 {url}", flush=True)
        if state["stop_reason"] is None:
            if free_gb() < MIN_FREE_GB:
                state["stop_reason"] = "disk"
                crawler.stop()
                print(f"[crawl] 磁盘低于 {MIN_FREE_GB}GB，停止采集", flush=True)
            elif time.monotonic() - t0 > MAX_SECONDS:
                state["stop_reason"] = "time"
                crawler.stop()
                print(f"[crawl] 超过时长上限 {MAX_SECONDS}s，停止采集", flush=True)

    done = 0
    try:
        done = crawler.crawl(seeds, max_pages=args.max_pages, max_depth=args.max_depth,
                             progress=progress, max_pages_per_site=args.max_pages_per_site,
                             download_files=True)
    except KeyboardInterrupt:
        state["stop_reason"] = "keyboard"
        print("[crawl] 收到中断，保留已抓数据", flush=True)
    except Exception as e:
        state["stop_reason"] = f"error: {type(e).__name__}: {e}"
        print(f"[crawl][error] {type(e).__name__}: {e}", flush=True)
    finally:
        crawler._save_manifest()

    duration = time.monotonic() - t_start
    print(f"[crawl] 抓取结束：页面 {done}，附件 {crawler.files_downloaded}，耗时 {duration/60:.1f} 分钟", flush=True)

    baseline = load_jsonl(BASELINE)
    if not baseline:
        baseline = [e for e in load_jsonl(MANIFEST)]
    crawled_entries = list(crawler.manifest)
    merged, new_cnt, dropped = merge_manifests(baseline, crawled_entries)

    if not args.no_merge:
        with open(MANIFEST, "w", encoding="utf-8", newline="\n") as f:
            for e in merged:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
        print(f"[crawl] manifest 合并完成：基线 {len(baseline)} + 本次 {len(crawled_entries)} "
              f"-> {len(merged)} 条（新增 {new_cnt}，丢弃缺失文件 {dropped}）", flush=True)

    pages = sum(1 for e in merged if str(e.get("type", "html")).lower() == "html")
    files = len(merged) - pages
    fail_by_domain = Counter()
    fail_reason = {}
    for f in crawler.failures:
        h = host_of(f["url"]) or "?"
        fail_by_domain[h] += 1
        fail_reason.setdefault(h, f["reason"])
    dom_counts = Counter(host_of(e.get("url", "")) for e in merged)

    run = {
        "started_at": started_at,
        "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "duration_sec": round(duration, 1),
        "pages_fetched": done,
        "files_downloaded": crawler.files_downloaded,
        "stop_reason": state["stop_reason"],
        "disk_free_gb_before": round(disk_before, 2),
        "disk_free_gb_after": round(free_gb(), 2),
        "seed_total": len(probes),
        "seed_ok": sum(1 for p in probes if p["ok"]),
        "seed_failed": [p for p in probes if not p["ok"]],
        "manifest_baseline": len(baseline),
        "manifest_crawled": len(crawled_entries),
        "manifest_merged": len(merged),
        "manifest_pages": pages,
        "manifest_files": files,
        "manifest_new": new_cnt,
        "manifest_dropped_missing": dropped,
        "domain_counts": dict(dom_counts.most_common()),
        "fetch_failures": crawler.failures[:400],
        "fetch_failure_total": len(crawler.failures),
        "fetch_failure_by_domain": dict(fail_by_domain.most_common()),
        "fetch_failure_reason_sample": fail_reason,
    }
    with open(RUN_JSON, "w", encoding="utf-8") as f:
        json.dump(run, f, ensure_ascii=False, indent=1)
    print(f"[crawl] 运行报告 -> {RUN_JSON}", flush=True)
    print(f"[crawl] 合并后 manifest {len(merged)} 条（页面 {pages} / 附件 {files}）", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
