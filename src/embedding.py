# -*- coding: utf-8 -*-
"""词向量模型封装：bge-small-zh-v1.5（本地 sentence-transformers）。

- 懒加载单例，避免重复加载模型；
- 查询句自动加 bge 检索指令前缀；
- 输出 L2 归一化向量，便于与 faiss 内积检索配合。
"""
import os
import json
import threading
import numpy as np

import config

_QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："


class Embedder:
    def __init__(self, model_path=None):
        self.model_path = model_path or config.EMBED_MODEL_PATH
        self._model = None
        self._lock = threading.Lock()

    def load(self):
        if self._model is None:
            with self._lock:
                if self._model is None:
                    if not os.path.isdir(self.model_path):
                        raise FileNotFoundError(
                            f"词向量模型目录不存在：{self.model_path}\n"
                            f"请先运行 python scripts/download_models.py 下载模型。")
                    from sentence_transformers import SentenceTransformer
                    self._model = SentenceTransformer(self.model_path)
        return self._model

    @property
    def dim(self):
        # 从模型 config 读取隐藏层维度，避免硬编码 512
        cfg = os.path.join(self.model_path, "config.json")
        if os.path.exists(cfg):
            try:
                with open(cfg, "r", encoding="utf-8") as f:
                    return int(json.load(f).get("hidden_size", 512))
            except Exception:
                pass
        return 512

    def encode_documents(self, texts, batch_size=32, show_progress=False):
        model = self.load()
        return model.encode(
            texts, batch_size=batch_size, normalize_embeddings=True,
            show_progress_bar=show_progress, convert_to_numpy=True,
        ).astype("float32")

    def encode_queries(self, queries):
        model = self.load()
        q = [(_QUERY_PREFIX + x if not x.startswith(_QUERY_PREFIX) else x) for x in queries]
        return model.encode(
            q, normalize_embeddings=True, convert_to_numpy=True,
        ).astype("float32")


_embedder = None
_embedder_lock = threading.Lock()


def get_embedder():
    global _embedder
    if _embedder is None:
        with _embedder_lock:
            if _embedder is None:
                _embedder = Embedder()
    return _embedder
