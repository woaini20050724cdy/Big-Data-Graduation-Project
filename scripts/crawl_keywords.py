# -*- coding: utf-8 -*-
"""关键词补采（方案 A：离线补采）——五阶段：发现 → 抓取 → 质检 → 增量索引 → 审计。

只用官网（njupt.edu.cn）公开页面；不联网做问答，不把搜索结果当答案来源。
候选来自「本地已抓 HTML 的链接图 + 主题包种子」，按关键词/站点/排除词筛选。

用法::

    python scripts/crawl_keywords.py --profile tuimian --discover-only
    python scripts/crawl_keywords.py --keywords 校车,校医院 --max-pages 40
    python scripts/crawl_keywords.py --profile tuimian --max-pages 60 --auto-index --audit
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from collections import Counter
from urllib.parse import unquote, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
if os.path.join(ROOT, "vendor") not in sys.path:
    sys.path.insert(0, os.path.join(ROOT, "vendor"))

import config  # noqa: E402
from src.crawler import Crawler  # noqa: E402
from src.discover import build_plan, host_allowed, resolve_selection  # noqa: E402

RUNS_DIR = os.path.join(config.DATA_DIR, "crawl", "runs")
REPORT_DIR = config.REPORT_DIR
FILE_HINTS = ("名单", "汇总", "统计", "方案", "办法", "通知", "细则", "章程", "计划",
              "规定", "报告", "公示", "一览表", "简章", "说明", "指南")


class KeywordCrawler(Crawler):
    """只抓命中关键词的页面；附件只下命中关键词/文档线索的文件；记录失败与拒收。"""

    def __init__(self, *args, keywords=None, hosts=None, excludes=None, **kw):
        super().__init__(*args, **kw)
        self.keywords = [k for k in (keywords or []) if k]
        self.hosts = hosts or []
        self.excludes = [x for x in (excludes or []) if x]
        self.failures: list[dict] = []
        self._orig_get = self.session.get

        def _get(url, **kws):
            try:
                r = self._orig_get(url, **kws)
            except Exception as e:  # noqa: BLE001
                self.failures.append({"url": url,
                                      "reason": f"{type(e).__name__}: {str(e)[:80]}"})
                raise
            if r.status_code != 200:
                self.failures.append({"url": url, "reason": f"HTTP {r.status_code}"})
            return r

        self.session.get = _get

    def _match_text(self, *texts: str) -> bool:
        probe = " ".join(t for t in texts if t)
        if any(x in probe for x in self.excludes):
            return False
        return any(k in probe for k in self.keywords)

    def _link_match(self, url: str, label: str) -> bool:
        if not host_allowed(url, self.hosts):
            return False
        probe = f"{label} {unquote(url)}"
        if any(x in probe for x in self.excludes):
            return False
        if self._match_text(probe):
            return True
        # 同栏目的“下一页/末页”分页链接放行，便于翻完列表
        if any(w in label for w in ("下一页", "下页", "末页", "尾页")):
            return True
        return False

    def _handle_file_link(self, base, href):
        if not self.download_files or self._stop:
            return
        if self._page_files >= self.max_files_per_page or self.files_downloaded >= self.max_files:
            return
        from urllib.parse import urljoin
        full = urljoin(base, (href or "").strip())
        probe = unquote(full)
        if not self._match_text(probe) and not any(h in probe for h in FILE_HINTS):
            return
        super()._handle_file_link(base, href)


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _count_chunks() -> int:
    path = os.path.join(config.PROCESSED_DIR, "docs.jsonl")
    if not os.path.exists(path):
        return 0
    n = 0
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            if line.strip():
                n += 1
    return n


def _run_subprocess(cmd: list[str], tag: str) -> int:
    print(f"[{tag}] $ {' '.join(cmd[1:])}", flush=True)
    proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                            errors="replace")
    assert proc.stdout is not None
    for line in proc.stdout:
        line = line.rstrip()
        if line:
            print(line, flush=True)
    return proc.wait()


def _write_report(rep: dict) -> str:
    os.makedirs(RUNS_DIR, exist_ok=True)
    os.makedirs(REPORT_DIR, exist_ok=True)
    rid = rep["run_id"]
    with open(os.path.join(RUNS_DIR, f"{rid}.json"), "w", encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=2)
    with open(os.path.join(REPORT_DIR, f"crawl_{rid}.json"), "w", encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=2)
    p = rep.get("plan", {})
    fe = rep.get("fetch", {})
    ix = rep.get("index", {})
    au = rep.get("audit", {})
    lines = [
        f"# 关键词补采报告 `{rid}`",
        "",
        f"- 时间：{rep.get('started_at')} → {rep.get('finished_at')}（{rep.get('elapsed_s')}s）",
        f"- 主题包：{', '.join(p.get('profiles') or []) or '自定义'}",
        f"- 关键词：{', '.join(k.get('keyword', '') for k in (p.get('keywords') or []))[:300]}",
        f"- 站点：{', '.join(p.get('hosts') or [])}",
        f"- 候选：页面 {p.get('stats', {}).get('page_candidates')} / 附件 {p.get('stats', {}).get('file_candidates')}；"
        f"计划抓取 {p.get('max_pages')} 页、深度 {p.get('max_depth')}",
        "",
        "## 抓取结果",
        "",
        f"- 成功页面 **{fe.get('pages_ok', 0)}**；拒收空壳页 {fe.get('pages_rejected', 0)}",
        f"- 成功附件 **{fe.get('files_ok', 0)}**；拒收空壳/占位附件 {fe.get('files_rejected', 0)}",
        f"- 失败请求 {len(fe.get('failures') or [])}："
        + ("；".join(f"{reason} ×{cnt}" if cnt > 1 else str(reason)
                     for reason, cnt in Counter(
                         (y.get("reason") or "未知") for y in (fe.get("failures") or [])).most_common(6)) or "无"),
        "",
    ]
    if rep.get("discover_only"):
        lines += ["## 说明", "", "本次为 `--discover-only` 预览，未联网抓取、未改动数据。", ""]
    if ix.get("ran"):
        lines += ["## 索引", "",
                  f"- 增量重建：chunk {ix.get('chunks_before')} → **{ix.get('chunks_after')}**"
                  f"（新增 {ix.get('chunks_after', 0) - ix.get('chunks_before', 0)}）；返回码 {ix.get('rc')}", ""]
    if au.get("ran"):
        lines += ["## 审计", "", f"- 返回码 {au.get('rc')}；报告：{au.get('report', '')}", ""]
    if rep.get("error"):
        lines += ["## 错误", "", rep["error"], ""]
    md_path = os.path.join(REPORT_DIR, f"crawl_{rid}.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    rep["report_md"] = md_path.replace("\\", "/")
    rep["run_json"] = os.path.join(RUNS_DIR, f"{rid}.json").replace("\\", "/")
    with open(os.path.join(RUNS_DIR, f"{rid}.json"), "w", encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=2)
    return md_path


def main() -> int:
    ap = argparse.ArgumentParser(description="关键词补采（离线官网补采，五阶段）")
    ap.add_argument("--profiles", default="", help="主题包 id，逗号分隔")
    ap.add_argument("--profile", action="append", default=[], help="主题包 id（可多次）")
    ap.add_argument("--keywords", default="", help="自定义关键词，逗号分隔")
    ap.add_argument("--hosts", default="", help="限定站点（逗号分隔，支持 *.njupt.edu.cn）")
    ap.add_argument("--max-pages", type=int, default=0)
    ap.add_argument("--max-files", type=int, default=80)
    ap.add_argument("--max-depth", type=int, default=-1)
    ap.add_argument("--max-pages-per-site", type=int, default=30)
    ap.add_argument("--delay", type=float, default=0.3)
    ap.add_argument("--timeout", type=float, default=15.0)
    ap.add_argument("--download-files", dest="download_files", action="store_true", default=None)
    ap.add_argument("--no-download-files", dest="download_files", action="store_false")
    ap.add_argument("--discover-only", action="store_true")
    ap.add_argument("--force", action="store_true", help="重抓已入库 URL")
    ap.add_argument("--auto-index", action="store_true")
    ap.add_argument("--audit", action="store_true")
    ap.add_argument("--run-id", default="")
    args = ap.parse_args()

    run_id = args.run_id or ("kw_" + time.strftime("%Y%m%d_%H%M%S"))
    t0 = time.time()
    rep: dict = {"run_id": run_id, "started_at": _now(), "params": vars(args)}
    profile_ids = [x.strip() for x in (args.profiles.split(",") if args.profiles else [])
                   if x.strip()] + [x.strip() for x in args.profile if x.strip()]
    keywords = [x.strip() for x in args.keywords.replace("，", ",").split(",") if x.strip()]
    hosts = [x.strip() for x in args.hosts.replace("，", ",").split(",") if x.strip()]

    try:
        print(f"[0/5] 计划 run_id={run_id} profiles={profile_ids} keywords={keywords}", flush=True)
        plan = build_plan(profile_ids, keywords, hosts or None,
                          max_pages=args.max_pages or None,
                          max_depth=None if args.max_depth < 0 else args.max_depth,
                          download_files=args.download_files,
                          force=args.force, preview_limit=20)
        if plan.get("error"):
            print(f"[error] {plan['error']}", flush=True)
            rep["error"] = plan["error"]
            rep["finished_at"] = _now()
            rep["elapsed_s"] = round(time.time() - t0, 1)
            _write_report(rep)
            return 1
        rep["plan"] = {k: plan[k] for k in ("profiles", "keywords", "hosts", "excludes", "seeds",
                                            "max_pages", "max_depth", "download_files", "stats")}
        st = plan["stats"]
        print(f"[1/5] 发现候选：扫描 {st['scanned_pages']} 个本地页面；"
              f"页面候选 {st['page_candidates']}，附件候选 {st['file_candidates']}", flush=True)
        for x in plan.get("preview", {}).get("pages", [])[:10]:
            print(f"    · {x['score']:>3} {x['hits']} {x['url'][:100]}", flush=True)

        if args.discover_only:
            rep["discover_only"] = True
            rep["preview"] = plan.get("preview", {})
            rep["finished_at"] = _now()
            rep["elapsed_s"] = round(time.time() - t0, 1)
            md = _write_report(rep)
            print(f"[done] 预览完成（未联网）：候选 {st['page_candidates']} 页 / {st['file_candidates']} 附件；"
                  f"报告 {md}", flush=True)
            return 0

        kws = [k["keyword"] for k in plan["keywords"]]
        pages = plan["candidates"]["pages"][:plan["max_pages"]]
        files = plan["candidates"]["files"][:args.max_files] if plan["download_files"] else []
        seeds = [(p["url"], "关键词补采") for p in pages]

        chunks_before = _count_chunks()
        crawler = KeywordCrawler(keywords=kws, hosts=plan["hosts"], excludes=plan["excludes"],
                                 delay=args.delay, timeout=args.timeout)
        crawler.download_files = bool(plan["download_files"])
        crawler.max_files = min(args.max_files, config.CRAWL_MAX_FILES)
        crawler.max_files_per_page = config.CRAWL_MAX_FILES_PER_PAGE
        crawler.extra_meta = {
            "run_id": run_id,
            "profile_id": ",".join(plan.get("profiles") or []) or "custom",
            "keyword": ",".join(kws[:6]),
            "status": "ok", "quality": "ok",
        }
        crawler.link_filter = crawler._link_match
        rep["fetch"] = {"pages_ok": 0, "files_ok": 0, "pages_rejected": 0,
                        "files_rejected": 0, "failures": [], "rejected": []}
        print(f"[2/5] 抓取：{len(seeds)} 个候选页（深度≤{plan['max_depth']}，限速 {args.delay}s）", flush=True)
        if seeds:
            crawler.crawl(seeds, max_pages=plan["max_pages"], max_depth=plan["max_depth"],
                          max_pages_per_site=args.max_pages_per_site,
                          download_files=plan["download_files"])
        # 链接图里发现的附件候选（可能不在被爬页面上）直接补下
        if files:
            print(f"[2/5] 附件候选 {len(files)} 个，按预算下载", flush=True)
            for f in files:
                if crawler.files_downloaded >= crawler.max_files:
                    break
                ext = os.path.splitext(urlparse(f["url"]).path)[1].lower()
                if not ext:
                    continue
                crawler.extra_meta = dict(crawler.extra_meta)
                crawler.extra_meta["keyword"] = ",".join(f.get("hits") or kws[:3])[:120]
                crawler._download_file(f["url"], ext)
        crawler._save_manifest()
        rep["fetch"].update({
            "pages_ok": crawler.stats["pages_ok"],
            "files_ok": crawler.stats["files_ok"],
            "pages_rejected": crawler.stats["pages_rejected"],
            "files_rejected": crawler.stats["files_rejected"],
            "failures": crawler.failures[:200],
            "rejected": crawler.rejected[:200],
        })
        print(f"[3/5] 质检与入库：页面 {crawler.stats['pages_ok']}（拒收空壳 {crawler.stats['pages_rejected']}）；"
              f"附件 {crawler.stats['files_ok']}（拒收空壳/占位 {crawler.stats['files_rejected']}）；"
              f"失败请求 {len(crawler.failures)}", flush=True)

        rep["index"] = {"ran": False, "chunks_before": chunks_before, "chunks_after": chunks_before}
        if args.auto_index:
            print("[4/5] 增量重建索引", flush=True)
            rc = _run_subprocess([sys.executable, "-X", "utf8",
                                  os.path.join("scripts", "rebuild_index_incremental.py")],
                                 "index")
            chunks_after = _count_chunks()
            rep["index"] = {"ran": True, "rc": rc, "chunks_before": chunks_before,
                            "chunks_after": chunks_after}
            print(f"[4/5] 索引完成：chunk {chunks_before} → {chunks_after}", flush=True)
        else:
            print("[4/5] 跳过建索引（加 --auto-index 自动重建）", flush=True)

        rep["audit"] = {"ran": False}
        if args.audit:
            print("[5/5] 语料覆盖度审计", flush=True)
            rc = _run_subprocess([sys.executable, "-X", "utf8",
                                  os.path.join("scripts", "audit_corpus.py")], "audit")
            import glob
            files_aux = sorted(glob.glob(os.path.join(REPORT_DIR, "corpus_audit_*.json")))
            rep["audit"] = {"ran": True, "rc": rc,
                            "report": files_aux[-1] if files_aux else ""}
        else:
            print("[5/5] 跳过审计（加 --audit 运行）", flush=True)

        rep["finished_at"] = _now()
        rep["elapsed_s"] = round(time.time() - t0, 1)
        md = _write_report(rep)
        print(f"[done] 关键词补采完成：新增页面 {rep['fetch']['pages_ok']}、附件 {rep['fetch']['files_ok']}；"
              f"报告 {md}", flush=True)
        return 0
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        rep["error"] = f"{type(exc).__name__}: {exc}"
        rep["finished_at"] = _now()
        rep["elapsed_s"] = round(time.time() - t0, 1)
        try:
            _write_report(rep)
        except Exception:  # noqa: BLE001
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
