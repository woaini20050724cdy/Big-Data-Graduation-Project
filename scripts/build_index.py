# -*- coding: utf-8 -*-
"""构建检索索引：预处理分块 -> 词向量 -> BM25 + faiss，持久化到 data/index/。"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.preprocess import build_documents, load_documents
from src.embedding import get_embedder
from src.retriever import Retriever


def main():
    from src import build_lock

    with build_lock.building("build_index.py"):
        n = build_documents(progress=lambda i, t, u: print(f"分块[{i}/{t}] {u}"))
        docs = load_documents()
        print(f"读取 {len(docs)} 个 chunk，开始向量化（首次加载词向量模型稍慢）...")
        emb = get_embedder()
        ret = Retriever().build(docs, embedder=emb)
        ret.save()
        print(f"索引构建完成：{ret.size} 个 chunk，已保存到 data/index/")


if __name__ == "__main__":
    main()
