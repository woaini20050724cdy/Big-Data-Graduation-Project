# -*- coding: utf-8 -*-
"""生成数据采集覆盖报告 data/report/crawl_coverage.md。

与 data/report/coverage.md 使用同一套 110 关键词口径（复用 scripts/coverage_audit.py
的 GROUPS / analyze / classify），本报告侧重「采集侧」指标：
抓取量、manifest 构成、按 category/域名统计、关键词覆盖汇总与缺口、失败站点。

用法：python scripts/crawl_coverage.py
"""
import os
import re
import sys
import json
import time
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "vendor"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import config  # noqa: E402
from coverage_audit import GROUPS, KEYWORDS, analyze, summarize, classify  # noqa: E402

REPORT_DIR = config.REPORT_DIR
OUT_MD = os.path.join(REPORT_DIR, "crawl_coverage.md")
RUN_JSON = os.path.join(REPORT_DIR, "crawl_run.json")
TARGET_JSON = os.path.join(REPORT_DIR, "targeted_run.json")
INDEX_JSON = os.path.join(REPORT_DIR, "index_build.json")
COVERAGE_JSON = os.path.join(REPORT_DIR, "coverage.json")
MANIFEST = os.path.join(config.RAW_DIR, "manifest.jsonl")
BASELINE = os.path.join(config.RAW_DIR, "manifest_baseline.jsonl")
RAW_DOCS = os.path.join(config.PROCESSED_DIR, "docs.jsonl")
INDEX_DOCS = os.path.join(config.INDEX_DIR, "docs.jsonl")


def load_jsonl(path):
    items = []
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        items.append(json.loads(line))
                    except Exception:
                        pass
    return items


def load_json(path):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def host_of(url):
    m = re.match(r"https?://([^/]+)", url or "")
    return m.group(1).lower() if m else "?"


def dir_size(path):
    total = 0
    for root, _, files in os.walk(path):
        for fn in files:
            try:
                total += os.path.getsize(os.path.join(root, fn))
            except OSError:
                pass
    return total


def human_mb(n):
    return f"{n / 1024 / 1024:.1f} MB"


def free_gb():
    import shutil
    try:
        return shutil.disk_usage(config.DATA_DIR).free / (1024 ** 3)
    except Exception:
        return 0.0


def main():
    os.makedirs(REPORT_DIR, exist_ok=True)
    manifest = load_jsonl(MANIFEST)
    baseline = load_jsonl(BASELINE)
    docs = load_jsonl(RAW_DOCS) or load_jsonl(INDEX_DOCS)
    run = load_json(RUN_JSON)
    targeted = load_json(TARGET_JSON)
    idx = load_json(INDEX_JSON)
    cov = load_json(COVERAGE_JSON)

    pages = [e for e in manifest if str(e.get("type", "html")).lower() == "html"]
    files = [e for e in manifest if str(e.get("type", "html")).lower() != "html"]

    # 关键词：优先复用 coverage.json（保证与 coverage.md 完全一致），否则现算
    if cov.get("keywords") and cov.get("chunks") == len(docs):
        rows = cov["keywords"]
        summary = cov.get("summary") or summarize(rows)
    else:
        rows = analyze(docs)
        summary = summarize(rows)

    cat_counts = Counter(e.get("category") or "未分类" for e in manifest)
    cat_pages = Counter(e.get("category") or "未分类" for e in pages)
    cat_files = Counter(e.get("category") or "未分类" for e in files)
    cat_chunks = Counter(d.get("category") or "未分类" for d in docs)
    dom_counts = Counter(host_of(e.get("url")) for e in manifest)
    dom_pages = Counter(host_of(e.get("url")) for e in pages)
    dom_chunks = Counter(host_of(d.get("url")) for d in docs)
    src_cnt = Counter()
    for d in docs:
        src_cnt[classify(d)] += 1

    missing = [r for r in rows if r["total"] == 0]
    few = [r for r in rows if 0 < r["total"] < 3]

    L = []
    A = L.append
    A("# 南邮 RAG 数据采集覆盖报告")
    A("")
    A(f"- 生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}")
    A(f"- 关键词口径：与 `data/report/coverage.md` 一致的 **{len(KEYWORDS)}** 个关键词（{len(GROUPS)} 个主题分组）")
    if run.get("started_at"):
        A(f"- 全站采集：{run.get('started_at')} → {run.get('finished_at')}，"
          f"耗时 {run.get('duration_sec', 0) / 60:.1f} 分钟")
    if targeted.get("started_at"):
        A(f"- 定向补采：耗时 {targeted.get('duration_sec', 0) / 60:.1f} 分钟，"
          f"页面 {targeted.get('pages_fetched', 0)}，新增附件 {targeted.get('files_new', 0)}")
    if idx.get("duration_sec"):
        A(f"- 索引构建：{idx['chunks']} chunk，耗时 {idx['duration_sec'] / 60:.1f} 分钟")
    A("")

    A("## 1. 总览")
    A("")
    A("| 指标 | 数值 |")
    A("| --- | --- |")
    A(f"| 本次全站抓取页面数 | {run.get('pages_fetched', 0)} |")
    A(f"| 本次全站新增附件数 | {run.get('files_downloaded', 0)} |")
    if targeted:
        A(f"| 定向补采页面数 | {targeted.get('pages_fetched', 0)} |")
        A(f"| 定向补采新增附件数 | {targeted.get('files_new', 0)} |")
    A(f"| 旧数据基线条目（重建） | {len(baseline)} |")
    A(f"| 合并后 manifest 条目 | **{len(manifest)}**（页面 {len(pages)} / 附件 {len(files)}） |")
    A(f"| 索引 chunk 数 | **{len(docs)}** |")
    A(f"| 覆盖站点（子域）数 | {len(dom_counts)} |")
    A(f"| 原始数据体积 | {human_mb(dir_size(config.RAW_DIR))} |")
    A(f"| 索引体积 | {human_mb(dir_size(config.INDEX_DIR))} |")
    A(f"| 磁盘剩余 | {free_gb():.1f} GB |")
    A("")
    A(f"- 全站采集停止原因：{run.get('stop_reason') or '正常跑满页数/队列'}")
    A(f"- 种子可用 {run.get('seed_ok', 0)} / {run.get('seed_total', 0)}，"
      f"页面抓取失败请求 {run.get('fetch_failure_total', 0)} 次")
    A("")

    A("## 2. 按 category 统计")
    A("")
    A("| category | manifest 条目 | 页面 | 附件 | chunk |")
    A("| --- | ---: | ---: | ---: | ---: |")
    for c, n in cat_counts.most_common():
        A(f"| {c} | {n} | {cat_pages.get(c, 0)} | {cat_files.get(c, 0)} | {cat_chunks.get(c, 0)} |")
    A("")

    A("## 3. 按域名统计（Top 40）")
    A("")
    A("| 域名 | manifest 条目 | 页面 | chunk |")
    A("| --- | ---: | ---: | ---: |")
    top = dom_counts.most_common(40)
    for d, n in top:
        A(f"| {d} | {n} | {dom_pages.get(d, 0)} | {dom_chunks.get(d, 0)} |")
    rest = len(dom_counts) - len(top)
    if rest > 0:
        A(f"| （其余 {rest} 个站点） | {sum(dom_counts.values()) - sum(n for _, n in top)} | "
          f"{sum(dom_pages.values()) - sum(n for _, n in top)} | "
          f"{sum(dom_chunks.values()) - sum(n for _, n in top)} |")
    A("")

    A("## 4. 关键词覆盖（110 关键词口径）")
    A("")
    A(f"- 语料来源分类：政策/指南页 chunk **{src_cnt.get('policy', 0)}**，"
      f"新闻/动态页 chunk {src_cnt.get('news', 0)}，其他 {src_cnt.get('other', 0)}")
    A(f"- 汇总：✅ 覆盖 **{summary['ok']}** / ⚠️ 偏少 **{summary['few']}** / ❌ 缺失 **{summary['missing']}**")
    A(f"- 政策/指南页有命中的关键词：**{summary['policy_hit']} / {summary['total']}**")
    A("")
    A("| 主题 | 关键词数 | ✅ | ⚠️ | ❌ | 政策页命中 |")
    A("| --- | ---: | ---: | ---: | ---: | ---: |")
    for g, s in summary["groups"].items():
        A(f"| {g} | {s['total']} | {s['ok']} | {s['few']} | {s['missing']} | {s['policy_hit']} |")
    A("")
    A(f"逐关键词的「命中块数 / 政策页命中 / 新闻页命中 / 正文示例」见 "
      f"`data/report/coverage.md`（与本报告同源同口径）。")
    A("")
    A("### ❌ 零命中关键词")
    A("")
    A("、".join(f"`{r['keyword']}`" for r in missing) if missing else "无")
    A("")
    A("### ⚠️ 命中 1-2 块的关键词")
    A("")
    if few:
        A("、".join(f"`{r['keyword']}`({r['total']})" for r in few))
    else:
        A("无")
    A("")

    A("## 5. 抓取失败/跳过情况")
    A("")
    failed_seeds = run.get("seed_failed", [])
    A("### 5.1 不可达种子（DNS/连接失败，已跳过）")
    A("")
    if failed_seeds:
        A("| 种子 URL | category | 原因 |")
        A("| --- | --- | --- |")
        for s in failed_seeds:
            A(f"| {s.get('url')} | {s.get('category')} | {str(s.get('detail', ''))[:90]} |")
    else:
        A("无")
    A("")
    A("### 5.2 页面/附件请求失败（按域名）")
    A("")
    fb = run.get("fetch_failure_by_domain", {})
    fr = run.get("fetch_failure_reason_sample", {})
    if fb:
        A("| 域名 | 失败次数 | 典型原因 |")
        A("| --- | ---: | --- |")
        for d, n in sorted(fb.items(), key=lambda x: -x[1])[:25]:
            A(f"| {d} | {n} | {str(fr.get(d, ''))[:80]} |")
    else:
        A("无")
    A("")
    if targeted:
        A("### 5.3 定向补采失败")
        A("")
        A(f"- 失败请求 {targeted.get('failure_total', 0)} 次；"
          f"按域名：{json.dumps(targeted.get('failed_hosts', {}), ensure_ascii=False)}")
        A("")
    A("### 5.4 跳过的原因说明")
    A("")
    A("- 单站点页数配额 120 页/站（全站采集）、25 页/站（定向补采），达到配额不再入队；")
    A("- 全站页数上限 1500 页，到达后停止；")
    A("- 单页请求超时 15s / 非 200 状态码：直接跳过，不重试；")
    A("- 非 njupt.edu.cn 域名、静态资源（css/js/图片/压缩包）不入队；")
    A("- 附件：全局上限 300 个、单页 8 个、单文件 30MB，超限跳过；")
    A("- `tw` / `job` / `nic` / `gjjl` / `xyy` 等子域 DNS 无法解析（站点已下线或改名），已跳过。")
    A("")

    A("## 6. 说明")
    A("")
    A("- 采集范围仅限 `njupt.edu.cn` 及子域，延时 0.3s、超时 15s；")
    A("- 旧 manifest 曾被 `_save_manifest()` 覆盖，已通过 `scripts/rebuild_manifest.py` "
      "从历史索引 + 本地 HTML 链接图反推 URL 重建基线；`src/crawler.py` 改为合并写入，后续不再丢历史条目；")
    A("- 数据：`data/raw/manifest.jsonl`、`data/raw/manifest_baseline.jsonl`、"
      "`data/processed/docs.jsonl`、`data/index/`；")
    A("- 脚本：`scripts/crawl_njupt_full.py`（全站）、`scripts/crawl_targeted.py`（定向补采）、"
      "`scripts/rebuild_manifest.py`（基线重建）、`scripts/coverage_audit.py`（关键词审计）。")

    with open(OUT_MD, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(L) + "\n")
    print(f"[coverage] 已生成 {OUT_MD}")
    print(f"[coverage] manifest={len(manifest)}（页面 {len(pages)} / 附件 {len(files)}）"
          f" chunks={len(docs)} 关键词 ✅{summary['ok']} / ⚠️{summary['few']} / ❌{summary['missing']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
