# -*- coding: utf-8 -*-
"""剔除“二进制被当网页解码”的坏块：文档类 URL 且 CJK<5%，或含二进制魔数。

复用 dense.npy 按行切片，不重新编码；只重建 BM25+faiss。
"""
import json
import os
import re
import shutil
import sys
import time
from collections import Counter

import numpy as np

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import config  # noqa: E402
from src.retriever import Retriever, BM25, tokenize  # noqa: E402

CJK = re.compile(r"[\u4e00-\u9fff]")
DOC_EXT = {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx"}
BIN_MARKERS = ("%PDF", "endobj", "\x00", "PK\x03\x04")


def load_jsonl(path):
    rows = []
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def cjk_ratio(text):
    t = text or ""
    return len(CJK.findall(t)) / max(1, len(t))


def bad_reason(doc):
    text = doc.get("text") or ""
    ext = os.path.splitext((doc.get("url") or "").split("?")[0])[1].lower()
    r = cjk_ratio(text)
    if ext in DOC_EXT and r < 0.05:
        return "doc_low_cjk"
    if r < 0.2 and any(m in text for m in BIN_MARKERS):
        return "binary_marker"
    return None


def main():
    idx = config.INDEX_DIR
    docs_path = os.path.join(idx, "docs.jsonl")
    dense_path = os.path.join(idx, "dense.npy")
    bm25_path = os.path.join(idx, "bm25.pkl")
    proc_path = os.path.join(config.PROCESSED_DIR, "docs.jsonl")
    ts = time.strftime("%Y%m%d_%H%M%S")

    docs = load_jsonl(docs_path)
    dense = np.load(dense_path)
    if len(docs) != dense.shape[0]:
        raise SystemExit("docs 与 dense 行数不一致")

    keep, dropped = [], Counter()
    for i, d in enumerate(docs):
        reason = bad_reason(d)
        if reason:
            dropped[reason] += 1
        else:
            keep.append(i)
    clean_docs = [docs[i] for i in keep]
    clean_dense = dense[keep]
    print(f"原 docs={len(docs)} -> 清理后={len(clean_docs)}")
    print("剔除原因:", dict(dropped))
    if not clean_docs:
        raise SystemExit("清理后为空，停止")

    for p in (docs_path, dense_path, bm25_path, proc_path):
        if os.path.exists(p):
            shutil.copy2(p, p + f".{ts}.bak")

    print("重建 BM25 ...")
    ret = Retriever()
    ret.docs = clean_docs
    ret.bm25 = BM25([tokenize(d.get("text") or "") for d in clean_docs])
    ret.dense_matrix = clean_dense
    import faiss
    ret.faiss_index = faiss.IndexFlatIP(clean_dense.shape[1])
    ret.faiss_index.add(clean_dense)
    ret.emb = None
    ret.save()

    with open(proc_path, "w", encoding="utf-8") as f:
        for d in clean_docs:
            f.write(json.dumps(d, ensure_ascii=False) + "\n")

    low = sum(1 for d in clean_docs if cjk_ratio(d.get("text")) < 0.05)
    print(f"完成：docs={len(clean_docs)} dense={clean_dense.shape} "
          f"低CJK残留={low} 备份后缀=.{ts}.bak")


if __name__ == "__main__":
    main()
