# -*- coding: utf-8 -*-
"""清理索引中的占位符、完全重复块、导航主导短块。

复用已有 dense.npy（按行切片，不重新编码），只重建 BM25 与 faiss，
因此清理 20k 块只需 1~2 分钟，而不是重新编码的 20+ 分钟。
"""
import hashlib
import json
import os
import pickle
import re
import shutil
import sys
import time
from collections import Counter, defaultdict

import numpy as np

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import config  # noqa: E402
from src.retriever import Retriever, BM25, tokenize  # noqa: E402

PH = re.compile(r"\[(文件解析失败|无法解析旧版|无法解析)[^\]]*\]")
BOILER = re.compile(
    r"首页|大图切换|分享至|上一篇|下一篇|最新文章|最热文章|相关文章|返回顶部|"
    r"版权所有|Copyright|浏览次数|发布时间|文章来源|热门标签|更多>>|点击量|浏览量|技术支持")
POLICY_HINTS = ("gzzd", "xxgk", "jwc", "lib", "xsc", "yzb", "zs", "cwc", "dag",
                "bwc", "hqc", "yjs", "ygb", "exchange", "overseas", "admission")


def load_jsonl(path):
    rows = []
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def boiler_ratio(text):
    lines = [x for x in (text or "").splitlines() if x.strip()]
    if not lines:
        return 0.0
    return sum(1 for x in lines if BOILER.search(x)) / len(lines)


def is_policy(doc):
    u = (doc.get("url") or "").lower()
    return any(h in u for h in POLICY_HINTS)


def main():
    idx_dir = config.INDEX_DIR
    docs_path = os.path.join(idx_dir, "docs.jsonl")
    dense_path = os.path.join(idx_dir, "dense.npy")
    bm25_path = os.path.join(idx_dir, "bm25.pkl")
    proc_path = os.path.join(config.PROCESSED_DIR, "docs.jsonl")
    ts = time.strftime("%Y%m%d_%H%M%S")

    docs = load_jsonl(docs_path)
    dense = np.load(dense_path)
    if len(docs) != dense.shape[0]:
        raise SystemExit(f"docs ({len(docs)}) 与 dense ({dense.shape[0]}) 行数不一致，停止")

    # 1) 完全重复文本：每组保留一个（优先政策/指南页）
    groups = defaultdict(list)
    for i, d in enumerate(docs):
        t = (d.get("text") or "").strip()
        if t:
            groups[hashlib.md5(t.encode("utf-8", "ignore")).hexdigest()].append(i)
    chosen = []
    for idxs in groups.values():
        best = min(idxs, key=lambda i: (0 if is_policy(docs[i]) else 1, i))
        chosen.append(best)
    chosen = sorted(set(chosen))
    dup_dropped = len(docs) - len(chosen)

    # 2) 占位符 / 过短 / 导航主导
    keep = []
    reason = Counter()
    for i in chosen:
        t = (docs[i].get("text") or "").strip()
        if not t:
            reason["empty"] += 1
            continue
        if PH.search(t):
            reason["placeholder"] += 1
            continue
        if len(t) < 8:
            reason["too_short"] += 1
            continue
        if len(t) < 300 and boiler_ratio(t) > 0.6:
            reason["boiler"] += 1
            continue
        keep.append(i)

    clean_docs = [docs[i] for i in keep]
    clean_dense = dense[keep]
    print(f"原 docs={len(docs)} -> 清理后={len(clean_docs)}")
    print(f"重复文本丢弃={dup_dropped}，占位符={reason['placeholder']}，"
          f"空块={reason['empty']}，过短={reason['too_short']}，导航块={reason['boiler']}")

    # 备份
    for p in (docs_path, dense_path, bm25_path, proc_path):
        if os.path.exists(p):
            shutil.copy2(p, p + f".{ts}.bak")

    # 重建 BM25 + faiss（dense 按行切片复用）
    print("重建 BM25（jieba 分词中）...")
    ret = Retriever()
    ret.docs = clean_docs
    ret.bm25 = BM25([tokenize(d.get("text") or "") for d in clean_docs])
    ret.dense_matrix = clean_dense
    import faiss
    ret.faiss_index = faiss.IndexFlatIP(clean_dense.shape[1])
    ret.faiss_index.add(clean_dense)
    ret.emb = None
    ret.save()

    # processed 同步为清理后的 docs，避免审计读到旧数据
    with open(proc_path, "w", encoding="utf-8") as f:
        for d in clean_docs:
            f.write(json.dumps(d, ensure_ascii=False) + "\n")

    print(f"完成：docs={len(clean_docs)}  dense={clean_dense.shape}  "
          f"bm25_corpus={len(ret.bm25.corpus_tokens)}")
    print(f"备份后缀：.{ts}.bak")


if __name__ == "__main__":
    main()
