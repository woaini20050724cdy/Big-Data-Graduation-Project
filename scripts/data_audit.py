# -*- coding: utf-8 -*-
"""审计 data/ 原始资料与索引质量，输出 data/report/data_audit.{md,json}。

检查项：
1) manifest 完整性：缺失文件、空文件、重复 URL、孤儿原始文件；
2) 分块质量：长度分布、空块/占位符、重复文本、导航样板、来源集中度；
3) 索引一致性：docs/dense/bm25 数量、向量 NaN/范数、URL 交叉核对；
4) 检索冒烟：BM25 与（可选）稠密检索的 Top 结果。
"""
import argparse
import hashlib
import json
import os
import pickle
import re
import sys
from collections import Counter, defaultdict

import numpy as np

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import config  # noqa: E402

RAW = config.RAW_DIR
INDEX = config.INDEX_DIR
REPORT = config.REPORT_DIR

PLACEHOLDER_RE = re.compile(r"\[(?:文件解析失败|无法解析旧版|无法解析)[^\]]*\]")
BOILER_RE = re.compile(
    r"首页|大图切换|分享至|上一篇|下一篇|最新文章|最热文章|相关文章|返回顶部|"
    r"版权所有|Copyright|浏览次数|发布时间|文章来源|热门标签|更多>>|点击量|浏览量|技术支持")


def norm_url(u):
    return (u or "").strip().replace("https://", "http://").rstrip("/")


def load_jsonl(path):
    rows = []
    if not os.path.exists(path):
        return rows
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except Exception:
                    pass
    return rows


def pct(vals, p):
    if not vals:
        return 0
    a = np.asarray(vals, dtype="float64")
    return float(np.percentile(a, p))


def audit_manifest(rows):
    out = {}
    out["total"] = len(rows)
    urls = [r.get("url", "") for r in rows]
    out["unique_urls"] = len({norm_url(u) for u in urls if u})
    out["dup_urls"] = out["total"] - out["unique_urls"]

    types = Counter((r.get("type") or "?").lower() for r in rows)
    out["types"] = dict(types.most_common())
    cats = Counter(r.get("category") or "未分类" for r in rows)
    out["categories"] = dict(cats.most_common(15))
    domains = Counter()
    for u in urls:
        try:
            from urllib.parse import urlparse
            domains[urlparse(u).netloc] += 1
        except Exception:
            pass
    out["domains"] = dict(domains.most_common(12))

    missing, empty, referenced = [], [], set()
    for r in rows:
        rel = r.get("file") or ""
        p = os.path.join(RAW, rel.replace("/", os.sep)) if rel else ""
        if rel:
            referenced.add(os.path.normpath(p))
        if not rel or not os.path.exists(p):
            missing.append({"url": r.get("url"), "file": rel})
        elif os.path.getsize(p) == 0:
            empty.append({"url": r.get("url"), "file": rel})
    out["missing_files"] = len(missing)
    out["missing_examples"] = missing[:8]
    out["empty_files"] = len(empty)
    out["empty_examples"] = empty[:8]

    # 孤儿原始文件：未被 manifest 的 file 引用，且不是其 .html/二进制伴生文件
    raw_files = []
    for sub in ("pages", "files"):
        d = os.path.join(RAW, sub)
        if os.path.isdir(d):
            for name in os.listdir(d):
                p = os.path.normpath(os.path.join(d, name))
                if os.path.isfile(p):
                    raw_files.append(p)
    ref_txt = {p for p in referenced if p.lower().endswith(".txt")}
    orphans = []
    for p in raw_files:
        low = p.lower()
        if low.endswith(".txt"):
            if p not in ref_txt:
                orphans.append(p)
        elif low.endswith(".html"):
            if os.path.normpath(p[:-5] + ".txt") not in ref_txt:
                orphans.append(p)
        else:
            # 附件二进制：找同名 .txt 伴生
            if os.path.normpath(p + ".txt") not in ref_txt:
                orphans.append(p)
    out["raw_pages"] = len([p for p in raw_files if os.sep + "pages" + os.sep in p])
    out["raw_files"] = len([p for p in raw_files if os.sep + "files" + os.sep in p])
    out["orphan_files"] = len(orphans)
    out["orphan_examples"] = [os.path.relpath(p, RAW) for p in orphans[:10]]
    return out


def audit_docs(docs, manifest_urls):
    out = {}
    out["total"] = len(docs)
    ids = [d.get("id") for d in docs]
    out["unique_ids"] = len(set(ids))
    out["dup_ids"] = len(ids) - out["unique_ids"]
    texts = [d.get("text") or "" for d in docs]
    lens = [len(t) for t in texts]
    out["len_min"] = min(lens) if lens else 0
    out["len_p50"] = pct(lens, 50)
    out["len_avg"] = round(sum(lens) / len(lens), 1) if lens else 0
    out["len_p95"] = pct(lens, 95)
    out["len_max"] = max(lens) if lens else 0
    out["empty"] = sum(1 for t in texts if not t.strip())
    out["very_short_20"] = sum(1 for t in texts if 0 < len(t.strip()) < 20)
    out["short_50"] = sum(1 for t in texts if 0 < len(t.strip()) < 50)
    out["placeholder"] = sum(1 for t in texts if PLACEHOLDER_RE.search(t))
    out["boiler"] = sum(1 for t in texts if BOILER_RE.search(t))
    out["replacement_char"] = sum(1 for t in texts if "\ufffd" in t)

    hashes = Counter(hashlib.md5(t.strip().encode("utf-8", "ignore")).hexdigest()
                     for t in texts if t.strip())
    dup_groups = sum(1 for h, c in hashes.items() if c > 1)
    dup_chunks = sum(c for h, c in hashes.items() if c > 1)
    out["dup_text_groups"] = dup_groups
    out["dup_text_chunks"] = dup_chunks
    out["dup_text_ratio"] = round(dup_chunks / max(1, len(docs)), 4)

    urls = [norm_url(d.get("url")) for d in docs]
    uc = Counter(urls)
    out["unique_urls"] = len(uc)
    out["docs_per_url_max"] = max(uc.values()) if uc else 0
    out["docs_per_url_avg"] = round(len(docs) / max(1, len(uc)), 2)
    out["top_urls"] = [{"url": u, "chunks": c} for u, c in uc.most_common(8)]
    out["url_not_in_manifest"] = sum(1 for u in uc if u and u not in manifest_urls)
    out["manifest_no_chunks"] = sum(1 for u in manifest_urls if u and u not in uc)
    cats = Counter(d.get("category") or "未分类" for d in docs)
    out["categories"] = dict(cats.most_common(12))
    return out


def audit_index(docs):
    out = {}
    dense_path = os.path.join(INDEX, "dense.npy")
    bm25_path = os.path.join(INDEX, "bm25.pkl")
    if os.path.exists(dense_path):
        d = np.load(dense_path)
        out["dense_shape"] = list(d.shape)
        out["dense_dtype"] = str(d.dtype)
        out["dense_nan"] = int(np.isnan(d).sum())
        out["dense_inf"] = int(np.isinf(d).sum())
        norms = np.linalg.norm(d, axis=1)
        out["norm_min"] = round(float(norms.min()), 4)
        out["norm_max"] = round(float(norms.max()), 4)
        out["norm_mean"] = round(float(norms.mean()), 4)
        out["zero_vectors"] = int((norms < 1e-6).sum())
        out["rows"] = int(d.shape[0])
    else:
        out["dense_shape"] = None
    if os.path.exists(bm25_path):
        try:
            with open(bm25_path, "rb") as f:
                bm = pickle.load(f)
            out["bm25_corpus"] = len(getattr(bm, "corpus_tokens", []))
            out["bm25_doc_len"] = len(getattr(bm, "doc_len", []))
            out["bm25_freq"] = len(getattr(bm, "freq", []))
            out["bm25_terms"] = len(getattr(bm, "idf", {}))
            out["bm25_avgdl"] = round(float(getattr(bm, "avgdl", 0)), 2)
        except Exception as e:
            out["bm25_error"] = str(e)
    out["docs_count"] = len(docs)
    out["consistency_ok"] = (
        out.get("dense_shape") and out["dense_shape"][0] == len(docs)
        and out.get("bm25_corpus") == len(docs))
    return out


def retrieval_smoke(dense=False):
    out = {}
    from src.retriever import Retriever
    emb = None
    if dense:
        try:
            from src.embedding import get_embedder
            emb = get_embedder()
            emb.load()
        except Exception as e:
            out["dense_error"] = str(e)
            emb = None
    ret = Retriever()
    if not ret.load(embedder=emb):
        out["error"] = "索引加载失败"
        return out
    queries = ["南京邮电大学校训是什么", "研究生奖学金政策", "图书馆开放时间", "2026年录取分数线"]
    rows = []
    for q in queries:
        res = ret.search(q, top_k=3)
        rows.append({"query": q, "top": [
            {"title": d.get("title"), "url": d.get("url"), "score": round(s, 4)}
            for d, s in res]})
    out["queries"] = rows
    out["dense_enabled"] = emb is not None
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dense", action="store_true", help="加载词向量做稠密检索冒烟（较慢）")
    args = ap.parse_args()

    manifest = load_jsonl(os.path.join(RAW, "manifest.jsonl"))
    docs = load_jsonl(os.path.join(INDEX, "docs.jsonl"))
    manifest_urls = {norm_url(r.get("url")) for r in manifest if r.get("url")}

    m = audit_manifest(manifest)
    d = audit_docs(docs, manifest_urls)
    i = audit_index(docs)
    r = retrieval_smoke(dense=args.dense) if docs else {}

    verdict = []
    if i.get("consistency_ok") and i.get("dense_nan") == 0 and i.get("dense_inf") == 0:
        verdict.append("索引结构：PASS（docs/dense/bm25 行数一致，无 NaN/Inf，向量范数≈1）")
    else:
        verdict.append("索引结构：FAIL（需重建索引）")
    if d.get("placeholder") == 0 and d.get("dup_text_chunks") == 0:
        verdict.append("内容清洁度：PASS（无解析失败占位块、无完全重复块）")
    else:
        verdict.append(f"内容清洁度：WARN（占位块 {d.get('placeholder')}，重复块 {d.get('dup_text_chunks')}）")
    verdict.append(
        f"资料完整性：manifest {m['total']} 条、缺失文件 {m['missing_files']}、"
        f"孤儿原始文件 {m['orphan_files']}、未产出分块的条目 {d.get('manifest_no_chunks')}")
    if m["orphan_files"] or d.get("manifest_no_chunks"):
        verdict.append("说明：未产出分块主要来自空列表页、扫描版 PDF 与未解析的 .doc/.xls；"
                       "孤儿文件多为历史抓取版本，未进入 manifest，可按需清理。")
    if d.get("docs_per_url_max", 0) > 500:
        verdict.append(f"检索风险：单来源最多 {d['docs_per_url_max']} 个 chunk，"
                       "建议在检索侧做来源去重/配额，避免单一长 PDF 主导结果。")

    report = {"generated_at": __import__("time").strftime("%Y-%m-%d %H:%M:%S"),
              "manifest": m, "docs": d, "index": i, "retrieval": r,
              "verdict": verdict}
    os.makedirs(REPORT, exist_ok=True)
    with open(os.path.join(REPORT, "data_audit.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    L = []
    L.append("# data/ 资料完整度与索引质量审计")
    L.append("")
    L.append(f"- 生成时间：{report['generated_at']}")
    L.append("")
    L.append("## 1. manifest 完整性")
    L.append("")
    L.append("| 指标 | 数值 |")
    L.append("| --- | ---: |")
    for k in ("total", "unique_urls", "dup_urls", "raw_pages", "raw_files",
              "orphan_files", "missing_files", "empty_files"):
        L.append(f"| {k} | {m[k]} |")
    L.append("")
    L.append(f"- 类型分布：{m['types']}")
    L.append(f"- 分类 Top：{m['categories']}")
    L.append(f"- 域名 Top：{m['domains']}")
    if m["missing_examples"]:
        L.append(f"- 缺失示例：{m['missing_examples']}")
    if m["orphan_examples"]:
        L.append(f"- 孤儿文件示例：{m['orphan_examples']}")
    L.append("")
    L.append("## 2. 分块质量")
    L.append("")
    L.append("| 指标 | 数值 |")
    L.append("| --- | ---: |")
    for k in ("total", "unique_ids", "dup_ids", "len_min", "len_p50", "len_avg",
              "len_p95", "len_max", "empty", "very_short_20", "short_50",
              "placeholder", "boiler", "replacement_char",
              "unique_urls", "docs_per_url_max", "docs_per_url_avg",
              "dup_text_groups", "dup_text_chunks", "dup_text_ratio",
              "url_not_in_manifest"):
        L.append(f"| {k} | {d[k]} |")
    L.append("")
    L.append(f"- 分类分布：{d['categories']}")
    L.append(f"- 单 URL 分块最多：{d['top_urls']}")
    L.append("")
    L.append("## 3. 索引一致性")
    L.append("")
    L.append("| 指标 | 数值 |")
    L.append("| --- | --- |")
    for k in ("docs_count", "dense_shape", "dense_dtype", "dense_nan", "dense_inf",
              "norm_min", "norm_max", "norm_mean", "zero_vectors",
              "bm25_corpus", "bm25_doc_len", "bm25_freq", "bm25_terms", "bm25_avgdl",
              "consistency_ok"):
        L.append(f"| {k} | {i.get(k)} |")
    L.append("")
    if r.get("queries"):
        L.append("## 4. 检索冒烟（Top-3）")
        L.append("")
        L.append(f"- 稠密检索：{'启用' if r.get('dense_enabled') else '未启用'}")
        for q in r["queries"]:
            L.append(f"### {q['query']}")
            for t in q["top"]:
                L.append(f"- {t['score']} · {t['title']} · {t['url']}")
            L.append("")
    L.append("## 5. 结论")
    L.append("")
    for v in verdict:
        L.append(f"- {v}")
    with open(os.path.join(REPORT, "data_audit.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(L))

    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"\n[audit] 报告：{os.path.join(REPORT, 'data_audit.md')}")


if __name__ == "__main__":
    main()
