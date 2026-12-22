# -*- coding: utf-8 -*-
"""定向补采：针对关键词覆盖缺口，从本地 HTML 链接图找候选，再按需联网补抓。

思路（低成本、不打乱全局 BFS）：
1. 扫描 data/raw/pages/*.html 的全部 <a href>，用「锚文本 + title + URL 解码」匹配目标关键词；
2. 候选分两类：页面（未入 manifest 的）与附件（PDF/Word/Excel）；
3. 页面候选按「命中关键词数 + 政策站点加权」排序，作为 depth=1 种子交给 Crawler 抓取
   （只抓未入库 URL，已入库的预置进 visited，避免重复请求）；
4. 附件候选直接用 Crawler._download_file 下载并抽取文本；
5. 结束后合并进 data/raw/manifest.jsonl（与已有条目去重，新条目优先）并写运行统计。

用法：
    python scripts/crawl_targeted.py --scan-only     # 只看候选，不联网
    python scripts/crawl_targeted.py --max-pages 200
"""
import os
import re
import sys
import json
import time
import shutil
import argparse
from collections import Counter, defaultdict
from urllib.parse import urljoin, urlparse, urldefrag, unquote

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "vendor"))

import config  # noqa: E402
from src.crawler import Crawler, decode_bytes  # noqa: E402

try:
    import requests
    requests.packages.urllib3.disable_warnings()
except Exception:
    pass
from bs4 import BeautifulSoup  # noqa: E402

MANIFEST = os.path.join(config.RAW_DIR, "manifest.jsonl")
REPORT_DIR = config.REPORT_DIR
OUT_JSON = os.path.join(REPORT_DIR, "targeted_run.json")
CANDS_JSON = os.path.join(REPORT_DIR, "targeted_candidates.json")

TARGETS = [
    # 零命中（12）
    "校车", "校医院", "学院设置", "夏令营", "交换项目", "校园地图", "澡堂",
    "论文查重", "科研训练", "医保", "落户", "住宿费",
    # 命中偏少（10）
    "交换生", "校史馆", "专业介绍", "暑期学校", "办事指南", "辅修",
    "心理咨询", "派遣", "借阅规则", "大创",
]

# 定向补采的显式种子（依据本地链接图与栏目结构人工挑选，均为政策/指南/服务类入口）
EXTRA_SEEDS = [
    # 新生/生活服务：澡堂、校车、校园地图、校医院、医保
    ("https://zs.njupt.edu.cn/2026/0911/c2585a308356/page.htm", "定向:新生报到指南"),
    ("https://zs.njupt.edu.cn/2572/list.htm", "定向:校园生活"),
    ("https://www.njupt.edu.cn/_t44/147/list.htm", "定向:班车时刻表/校车"),
    ("https://www.njupt.edu.cn/17230/list.htm", "定向:校区地图"),
    ("https://hqc.njupt.edu.cn/4997/list.htm", "定向:校医院/门诊部"),
    ("https://hqc.njupt.edu.cn/2026/0104/c5002a295789/page.htm", "定向:医保报销"),
    ("https://hqc.njupt.edu.cn/2025/0905/c5002a288194/page.htm", "定向:洗浴/澡堂"),
    ("https://fwlc.njupt.edu.cn/2021/1028/c14746a207981/page.htm", "定向:门诊部就诊流程"),
    ("https://fwlc.njupt.edu.cn/2021/1028/c14746a207980/page.htm", "定向:学生医保"),
    # 夏令营 / 暑期学校 / 交换项目 / 交换生
    ("https://yzb.njupt.edu.cn/_t632/2026/0630/c7797a305598/page.htm", "定向:夏令营"),
    ("https://yzb.njupt.edu.cn/7816/list.htm", "定向:招生学院/学院设置"),
    ("https://yzb.njupt.edu.cn/xyjs_11534/list.htm", "定向:学院介绍"),
    ("https://jwc.njupt.edu.cn/1555/list.htm", "定向:访学生/交换生"),
    ("https://pg.njupt.edu.cn/2021/0310/c974a188465/page.htm", "定向:国际交流项目/交换项目"),
    ("https://cs.njupt.edu.cn/sqxxsy/list.htm", "定向:暑期学校"),
    ("https://cs.njupt.edu.cn/2021sqxx/list.htm", "定向:暑期学校"),
    ("https://pg.njupt.edu.cn/2025/0910/c1071a288463/page.htm", "定向:暑期学校"),
    # 论文查重 / 学术规范
    ("https://pg.njupt.edu.cn/2024/1213/c14020a276435/page.htm", "定向:学位论文检测/论文查重"),
    ("https://kxjsc.njupt.edu.cn/xswyh_13598/list.htm", "定向:学术不端查处"),
    ("https://lib.njupt.edu.cn/1385/list.htm", "定向:借阅规则"),
    # 办事指南 / 学生事务 / 校车交通
    ("https://bwc.njupt.edu.cn/zajt/list.htm", "定向:治安交通/校车"),
    ("https://bwc.njupt.edu.cn/jtaqsj/list.htm", "定向:交通安全"),
    ("https://xsc.njupt.edu.cn/fwzn/list.htm", "定向:服务指南"),
    ("https://xsc.njupt.edu.cn/1154/list.htm", "定向:服务指南"),
    ("https://jwc.njupt.edu.cn/1502/list.htm", "定向:办事流程"),
    ("https://jwc.njupt.edu.cn/1503/list.htm", "定向:学生事务"),
    ("https://gzzd.njupt.edu.cn/xs/list.htm", "定向:学生规章制度"),
    ("https://rsc.njupt.edu.cn/589/list.htm", "定向:人事办事指南"),
    ("https://serve.njupt.edu.cn/", "定向:办事大厅"),
]

# 附件候选的语义线索（锚文本命中即可下载，用于政策文件类 PDF/Word）
FILE_HINTS = ("交换", "项目", "访学", "夏令营", "暑期学校", "洗浴", "浴室", "医保",
              "校车", "班车", "查重", "检测", "借阅", "地图", "住宿", "校医院",
              "门诊", "新生", "入学", "指南", "办法", "细则")

# 政策/指南类站点（用于加权与报告分组）
POLICY_HOSTS = {
    "gzzd.njupt.edu.cn", "xxgk.njupt.edu.cn", "jwc.njupt.edu.cn", "lib.njupt.edu.cn",
    "xsc.njupt.edu.cn", "yzb.njupt.edu.cn", "zs.njupt.edu.cn", "cwc.njupt.edu.cn",
    "dag.njupt.edu.cn", "bwc.njupt.edu.cn", "hqc.njupt.edu.cn", "exchange.njupt.edu.cn",
    "yjs.njupt.edu.cn", "ygb.njupt.edu.cn", "overseas.njupt.edu.cn", "admission.njupt.edu.cn",
    "pg.njupt.edu.cn", "pgzx.njupt.edu.cn", "xkb.njupt.edu.cn", "jijin.njupt.edu.cn",
}
NEWS_HOSTS = {"news.njupt.edu.cn", "xw.njupt.edu.cn"}

_SKIP_EXT = (".css", ".js", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".svg",
             ".woff", ".woff2", ".ttf", ".eot", ".mp4", ".mp3", ".zip", ".rar",
             ".7z", ".exe", ".apk")


def md5u(u):
    import hashlib
    return hashlib.md5(u.encode("utf-8")).hexdigest()[:16]


def url_key(u):
    return (u or "").strip().replace("https://", "http://").rstrip("/")


def host_of(u):
    return (urlparse(u).netloc or "").lower()


def load_jsonl(path):
    out = []
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except Exception:
                        pass
    return out


def is_policy_url(u):
    return host_of(u) in POLICY_HOSTS


def is_news_url(u):
    h = host_of(u)
    if h in NEWS_HOSTS:
        return True
    # 带日期文章页 /YYYY/MMDD/cNNNaNNNN/page.htm
    return bool(re.search(r"/20\d{2}/\d{4}/c\d+a\d+/page\.(htm|html|psp)$", urlparse(u).path))


class TargetedCrawler(Crawler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.failures = []
        self._orig_get = self.session.get

        def _get(url, **kw):
            try:
                r = self._orig_get(url, **kw)
            except Exception as e:
                self.failures.append({"url": url, "reason": f"{type(e).__name__}: {str(e)[:90]}"})
                raise
            if r.status_code != 200:
                self.failures.append({"url": url, "reason": f"HTTP {r.status_code}"})
            return r

        self.session.get = _get


def scan_candidates():
    """扫描本地 HTML 链接图，返回 (页面候选, 附件候选, 每关键词统计)。"""
    pages_dir = os.path.join(config.RAW_DIR, "pages")
    entries = load_jsonl(MANIFEST)
    url_by_hash = {md5u(e.get("url", "")): e.get("url", "") for e in entries if e.get("url")}
    existing = {url_key(u) for u in url_by_hash.values() if u}
    html_files = [n for n in os.listdir(pages_dir) if n.endswith(".html")]
    print(f"[targeted] 扫描 {len(html_files)} 个本地 HTML，已知 URL {len(url_by_hash)} 个")

    page_cands = {}
    file_cands = {}
    kw_stat = defaultdict(lambda: {"page": 0, "file": 0, "existing": 0, "examples": []})
    dl_exts = tuple(config.DOWNLOAD_EXTS)

    for fn in html_files:
        h = fn[:-5]
        base = url_by_hash.get(h)
        if not base:
            continue
        try:
            with open(os.path.join(pages_dir, fn), "r", encoding="utf-8", errors="ignore") as f:
                html = f.read()
        except Exception:
            continue
        soup = BeautifulSoup(html, "html.parser")
        for a in soup.find_all("a", href=True):
            href = (a.get("href") or "").strip()
            if not href or href.lower().startswith(("javascript:", "mailto:", "#", "tel:")):
                continue
            label = " ".join((a.get_text(" ", strip=True) or "").split())
            title_attr = a.get("title") or ""
            probe = f"{label} {title_attr}"
            hits = [k for k in TARGETS if k in probe]
            if not hits and "%" in href:
                dec = unquote(href)
                hits = [k for k in TARGETS if k in dec]
            full = urldefrag(urljoin(base, href))[0]
            p = urlparse(full)
            if p.scheme not in ("http", "https"):
                continue
            if not any(p.netloc.endswith(d) or p.netloc == d for d in config.ALLOWED_DOMAINS):
                continue
            ext = os.path.splitext(p.path)[1].lower()
            if ext in dl_exts:
                kind = "file"
                target = file_cands
                if not hits:
                    # 附件按语义线索筛选（政策文件标题往往不含目标关键词）
                    hints = [h for h in FILE_HINTS if h in probe]
                    if not hints:
                        continue
                    hits = hints
            elif ext in _SKIP_EXT:
                continue
            else:
                kind = "page"
                target = page_cands
            if not hits:
                continue
            k = url_key(full)
            rec = target.get(k)
            if rec is None:
                target[k] = {
                    "url": full, "kind": kind, "hits": set(hits), "anchor": label[:80],
                    "source": base, "source_host": host_of(base),
                }
                for kw in hits:
                    kw_stat[kw][kind] += 1
                    if len(kw_stat[kw]["examples"]) < 3:
                        kw_stat[kw]["examples"].append(full)
            else:
                rec["hits"].update(hits)

    # 标记已入库候选
    for k, rec in list(page_cands.items()):
        if k in existing:
            for kw in rec["hits"]:
                kw_stat[kw]["existing"] += 1
            rec["existing"] = True
        else:
            rec["existing"] = False
    for k, rec in list(file_cands.items()):
        rec["existing"] = k in existing

    def score(rec):
        s = len(rec["hits"]) * 10
        if is_policy_url(rec["url"]):
            s += 6
        if rec["kind"] == "file":
            s += 4
        if is_news_url(rec["url"]):
            s -= 3
        return s

    pages = sorted((r for r in page_cands.values() if not r.get("existing")), key=score, reverse=True)
    files = sorted((r for r in file_cands.values() if not r.get("existing")), key=score, reverse=True)
    for r in pages + files:
        r["hits"] = sorted(r["hits"])
        r["score"] = score(r)
    return pages, files, {k: {kk: vv if kk != "examples" else vv
                              for kk, vv in v.items()} for k, v in kw_stat.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-pages", type=int, default=200)
    ap.add_argument("--max-files", type=int, default=80)
    ap.add_argument("--max-depth", type=int, default=1)
    ap.add_argument("--max-pages-per-site", type=int, default=25)
    ap.add_argument("--delay", type=float, default=0.3)
    ap.add_argument("--scan-only", action="store_true")
    args = ap.parse_args()

    os.makedirs(REPORT_DIR, exist_ok=True)
    t0 = time.time()
    pages, files, kw_stat = scan_candidates()

    # 人工挑选的政策/服务入口（仅保留未入库者）
    existing_keys = {url_key(e.get("url", "")) for e in load_jsonl(MANIFEST)}
    curated = []
    for u, cat in EXTRA_SEEDS:
        if url_key(u) in existing_keys:
            continue
        curated.append({"url": u, "kind": "page", "hits": ["定向"], "anchor": cat,
                        "source": "curated", "source_host": host_of(u),
                        "existing": False, "score": 100})
    if curated:
        print(f"[targeted] 追加人工挑选入口 {len(curated)} 个（未入库）")
    pages = curated + pages

    print(f"[targeted] 页面候选 {len(pages)} 个（未入库），附件候选 {len(files)} 个")
    per_kw_missing = {k: len([r for r in pages + files if k in r["hits"]]) for k in TARGETS}
    for k in TARGETS:
        print(f"  {k:<8} 可用候选 {per_kw_missing[k]:>3}  (已入库页面命中 {kw_stat.get(k, {}).get('existing', 0)})")

    with open(CANDS_JSON, "w", encoding="utf-8") as f:
        json.dump({
            "scanned_kw": TARGETS,
            "candidates_per_kw": per_kw_missing,
            "page_candidates": pages[:300],
            "file_candidates": files[:200],
            "kw_stat": kw_stat,
        }, f, ensure_ascii=False, indent=1)

    if args.scan_only:
        print("[targeted] --scan-only，不联网")
        return 0

    crawler = TargetedCrawler(raw_dir=config.RAW_DIR, delay=args.delay, timeout=15)
    crawler.max_files = 200
    crawler.max_files_per_page = 8
    crawler.max_pdf_bytes = 30 * 1024 * 1024
    crawler.download_files = True
    crawler.max_pages_per_site = args.max_pages_per_site

    # 已入库 URL 预置 visited（含 http/https 变体），避免重复下载
    for e in load_jsonl(MANIFEST):
        u = e.get("url") or ""
        if not u:
            continue
        crawler.visited.add(u)
        crawler.visited.add(u.replace("https://", "http://", 1))
        crawler.visited.add(u.replace("http://", "https://", 1))

    # 1) 直接下载关键词相关附件（PDF/Word 里的政策文件，正文价值高）
    n_files = 0
    for rec in files[:args.max_files]:
        ext = os.path.splitext(urlparse(rec["url"]).path)[1].lower()
        before = crawler.files_downloaded
        try:
            crawler._download_file(rec["url"], ext)
        except Exception as e:
            print(f"[targeted][warn] 附件失败 {rec['url']}: {type(e).__name__}: {e}")
        if crawler.files_downloaded > before:
            n_files += 1
    print(f"[targeted] 附件下载：新增 {n_files} 个（候选 {min(len(files), args.max_files)}）")

    # 2) 页面候选作为 depth=1 种子
    seeds = []
    for rec in pages[:args.max_pages]:
        if rec.get("source") == "curated":
            cat = rec.get("anchor") or "定向补采:指定入口"
        else:
            cat = "定向补采:" + "/".join(rec["hits"][:2])
        seeds.append((rec["url"], cat))
    print(f"[targeted] 页面种子 {len(seeds)} 个，开始抓取（depth={args.max_depth}）")

    state = {"stop": None}

    def progress(done, total, url):
        if done % 25 == 0 or done == 1:
            print(f"[targeted] {done}/{total} 页面 附件 {crawler.files_downloaded} "
                  f"({(time.time()-t0)/60:.1f}min) {url}", flush=True)
        try:
            free = shutil.disk_usage(config.DATA_DIR).free / (1024 ** 3)
            if free < 5 and not state["stop"]:
                state["stop"] = "disk"
                crawler.stop()
        except Exception:
            pass

    done = 0
    try:
        done = crawler.crawl(seeds, max_pages=args.max_pages, max_depth=args.max_depth,
                             progress=progress, max_pages_per_site=args.max_pages_per_site,
                             download_files=True)
    except KeyboardInterrupt:
        print("[targeted] 中断，保留已抓数据")
    except Exception as e:
        print(f"[targeted][error] {type(e).__name__}: {e}")
    finally:
        crawler._save_manifest()

    # 3) 校验并重写 manifest（与磁盘已有条目合并，新条目优先）
    merged = {}
    for e in load_jsonl(MANIFEST):
        k = url_key(e.get("url", ""))
        if k:
            merged[k] = e
    kept, dropped = [], 0
    for e in merged.values():
        p = os.path.join(config.RAW_DIR, e.get("file", "") or "")
        if e.get("file") and os.path.exists(p) and os.path.getsize(p) > 0:
            kept.append(e)
        else:
            dropped += 1
    kept.sort(key=lambda x: (str(x.get("category", "")), str(x.get("url", ""))))
    with open(MANIFEST, "w", encoding="utf-8", newline="\n") as f:
        for e in kept:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")

    pages_n = sum(1 for e in kept if str(e.get("type", "html")).lower() == "html")
    dur = time.time() - t0
    run = {
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "duration_sec": round(dur, 1),
        "candidate_pages": len(pages),
        "candidate_files": len(files),
        "page_seeds": len(seeds),
        "pages_fetched": done,
        "files_new": n_files,
        "manifest_total": len(kept),
        "manifest_pages": pages_n,
        "manifest_files": len(kept) - pages_n,
        "manifest_dropped_missing": dropped,
        "candidates_per_kw": per_kw_missing,
        "stop_reason": state["stop"],
        "failures": crawler.failures[:200],
        "failure_total": len(crawler.failures),
        "failed_hosts": dict(Counter(host_of(f["url"]) for f in crawler.failures).most_common(20)),
    }
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(run, f, ensure_ascii=False, indent=1)
    print(f"[targeted] 完成：页面 {done}，新附件 {n_files}，耗时 {dur/60:.1f} 分钟，"
          f"manifest {len(kept)} 条（页面 {pages_n} / 附件 {len(kept)-pages_n}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
