# -*- coding: utf-8 -*-
"""增量重建索引（REQ-13 元数据 + 新源文档并入，避免全量重编码）。

流程：
1. 备份当前 data/index 到 dev/backups/index_<时间戳>/；
2. 重新预处理（chunk 带 source_domain/source_level/source_title/source_url/year）；
3. 旧索引中 id 与 text 均未变的 chunk 直接复用 dense 行，仅编码新增/变更 chunk；
4. BM25 全量重建（分词开销小），faiss 用复用+新编码的矩阵重建，落盘。

用法::

    python scripts/rebuild_index_incremental.py            # 增量
    python scripts/rebuild_index_incremental.py --full     # 强制全量重编码
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

import config  # noqa: E402
from src.preprocess import build_documents, load_documents  # noqa: E402


def _backup_index() -> str:
    ts = time.strftime("%Y%m%d_%H%M%S")
    dest = os.path.join(config.BACKUP_DIR, f"index_{ts}")
    os.makedirs(dest, exist_ok=True)
    for name in ("docs.jsonl", "bm25.pkl", "dense.npy"):
        p = os.path.join(config.INDEX_DIR, name)
        if os.path.exists(p):
            shutil.copy2(p, os.path.join(dest, name))
    print(f"[backup] 旧索引已备份 -> {dest}")
    return dest


def _load_old_vectors() -> dict:
    """旧索引 id → (text, dense_row)；缺文件时返回空。"""
    import numpy as np
    docs_path = os.path.join(config.INDEX_DIR, "docs.jsonl")
    dense_path = os.path.join(config.INDEX_DIR, "dense.npy")
    if not (os.path.exists(docs_path) and os.path.exists(dense_path)):
        return {}
    matrix = np.load(dense_path)
    out = {}
    with open(docs_path, "r", encoding="utf-8") as f:
        for i, line in enumerate(f):
            if not line.strip():
                continue
            d = json.loads(line)
            if i < len(matrix):
                out[d["id"]] = (d.get("text", ""), matrix[i])
    return out


def _run(args) -> int:
    _backup_index()
    t0 = time.time()
    build_documents()
    docs = load_documents()
    print(f"[preprocess] 新 chunk 数：{len(docs)}")

    from src.retriever import embed_text

    old = {} if args.full else _load_old_vectors()
    reuse_idx, new_texts, new_pos = [], [], []
    for i, d in enumerate(docs):
        prev = old.get(d["id"])
        if prev is not None and prev[0] == d.get("text", ""):
            reuse_idx.append((i, prev[1]))
        else:
            new_texts.append(embed_text(d))
            new_pos.append(i)
    print(f"[incremental] 复用 {len(reuse_idx)} 行，新编码 {len(new_texts)} 块")

    import numpy as np
    from src.embedding import get_embedder
    from src.retriever import BM25, Retriever, tokenize

    emb = get_embedder()
    dim = None
    if reuse_idx:
        dim = reuse_idx[0][1].shape[0]
    new_matrix = None
    if new_texts:
        new_matrix = emb.encode_documents(new_texts, show_progress=True)
        dim = new_matrix.shape[1]
    matrix = np.zeros((len(docs), dim), dtype=np.float32)
    for i, row in reuse_idx:
        matrix[i] = row
    if new_matrix is not None:
        for k, i in enumerate(new_pos):
            matrix[i] = new_matrix[k]

    ret = Retriever()
    ret.docs = docs
    ret.bm25 = BM25([tokenize((d.get("title") or "") + " " + (d.get("text") or ""))
                     for d in docs])
    ret.emb = emb
    ret.dense_matrix = matrix
    import faiss
    ret.faiss_index = faiss.IndexFlatIP(dim)
    ret.faiss_index.add(matrix)
    ret.save()
    print(f"[done] 索引 {ret.size} chunk，耗时 {time.time() - t0:.1f}s -> {config.INDEX_DIR}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--full", action="store_true", help="强制全量重编码")
    ap.add_argument("--bm25-only", action="store_true", help="只重建 BM25（含标题），不重新编码向量")
    args = ap.parse_args()
    if args.bm25_only:
        import pickle
        from src.retriever import BM25, Retriever, tokenize
        docs = load_documents()
        bm = BM25([tokenize((d.get("title") or "") + " " + (d.get("text") or ""))
                   for d in docs])
        ret = Retriever()
        path = os.path.join(ret.index_dir, "bm25.pkl")
        with open(path, "wb") as f:
            pickle.dump(bm, f)
        print(f"[bm25] 重建 {len(docs)} 篇（标题+正文） -> {path}")
        return 0
    from src import build_lock
    with build_lock.building("rebuild_index_incremental.py"):
        return _run(args)


if __name__ == "__main__":
    raise SystemExit(main())