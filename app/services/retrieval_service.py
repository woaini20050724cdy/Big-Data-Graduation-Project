# -*- coding: utf-8 -*-
"""检索服务：Retriever 全局单例 + 独立线程池 + 索引版本号。

- faiss 只读检索线程安全，BM25 纯计算无共享写 → 直接多线程；
- 词向量编码是与 torch 交互的重活，统一丢进 ``max_workers=1`` 的线程池，
  避免与 API 等待、BM25 抢核（同时把 torch 线程数限制在 2）；
- ``index_version`` = docs.jsonl 的 mtime+size 摘要，用于答案缓存失效与 /health。
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import threading
from concurrent.futures import ThreadPoolExecutor

from app.core.logging import get_logger
from app.core.settings import Settings

log = get_logger(__name__)


class IndexNotReady(RuntimeError):
    """索引尚未构建（data/index 缺失或不完整）。"""


class RetrievalService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._retriever = None
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="retrieval")
        self.index_version = ""
        self.index_size = 0
        self.dense_enabled = False
        self.error: str | None = None

    # ---------------- 加载 ----------------
    def _compute_version(self, docs_path: str) -> str:
        try:
            st = os.stat(docs_path)
            raw = f"{st.st_mtime_ns}:{st.st_size}".encode()
            return hashlib.sha1(raw).hexdigest()[:12]
        except OSError:
            return ""

    def _load(self):
        with self._lock:
            if self._retriever is not None:
                return self._retriever
            docs_path = os.path.join(str(self.settings.index_dir), "docs.jsonl")
            if not os.path.exists(docs_path):
                raise IndexNotReady(f"索引不存在：{docs_path}")
            try:
                import torch
                torch.set_num_threads(int(self.settings.embed_threads))
            except Exception:
                pass

            emb = None
            self.dense_enabled = False
            try:
                from src.embedding import get_embedder
                emb = get_embedder()
                emb.load()
                self.dense_enabled = True
            except Exception as exc:  # 词向量不可用 → 纯 BM25
                log.warning("词向量不可用，降级为 BM25 检索：%s", exc)
                self.error = f"dense_unavailable: {exc}"
                emb = None

            from src.retriever import Retriever
            ret = Retriever(index_dir=str(self.settings.index_dir))
            if not ret.load(embedder=emb):
                raise IndexNotReady(f"索引加载失败：{docs_path}")

            self._retriever = ret
            self.index_size = ret.size
            self.index_version = self._compute_version(docs_path)
            self.error = None
            return ret

    async def ensure_loaded(self):
        """异步加载（首次调用付一次 I/O + 模型加载成本）。"""
        try:
            return await asyncio.get_running_loop().run_in_executor(self._executor, self._load)
        except IndexNotReady as exc:
            self.error = str(exc)
            raise

    def _search(self, query: str, top_k: int | None):
        ret = self._load()
        results = ret.search(query, top_k)
        conf = ret.raw_confidence(query)
        return results, conf

    async def search_with_conf(self, query: str, top_k: int | None = None):
        """一次调用同时拿到检索结果与原始置信度（合并旧版重复检索）。"""
        return await asyncio.get_running_loop().run_in_executor(
            self._executor, self._search, query, top_k)

    def scan_terms(self, terms, limit: int = 5):
        """字面扫描：找同时包含全部关键词的块（如“公办”这类低频专名，向量检索常漏）。"""
        terms = [t for t in terms if t]
        if not terms:
            return []
        ret = self._load()
        hits = [doc for doc in ret.docs
                if all(t in (doc.get("text") or "") for t in terms)]
        return [(doc, 0.9) for doc in hits[:limit]]

    def scan_titles(self, terms, limit: int = 3):
        """标题扫描：按页面标题定位文档（如“2026年…招生章程”这类页面级问题）。"""
        terms = [t for t in terms if t]
        if not terms:
            return []
        ret = self._load()
        hits = [doc for doc in ret.docs
                if all(t in (doc.get("title") or "") for t in terms)]
        return [(doc, 0.95) for doc in hits[:limit]]

    def scan_titles_any(self, any_of, limit: int = 40):
        """标题扫描（任一匹配）：按标题找统计/人数这类正文是表格的页面。"""
        terms = [t for t in (any_of or []) if t]
        if not terms:
            return []
        ret = self._load()
        hits = []
        for doc in ret.docs:
            title = doc.get("title") or ""
            if any(t in title for t in terms):
                hits.append((doc, 0.9))
                if len(hits) >= limit:
                    break
        return hits

    # ---------------- R1 小检索→大上下文（邻域回捞） ----------------
    def neighbors(self, doc: dict, radius: int = 2, exclude_ids=None):
        """按 (url, chunk_index) 回捞同一文档的相邻块（Parent Document / Small-to-Big）。

        小块保证检索命中精度，命中后把所在章节邻域一起送给模型，避免条款被切断。
        """
        url = doc.get("url") or ""
        try:
            ci = int(doc.get("chunk_index") or 0)
        except (TypeError, ValueError):
            ci = 0
        ret = self._load()
        cache = getattr(self, "_url_index", None)
        if cache is None or getattr(self, "_url_index_ver", None) != self.index_version:
            idx: dict[str, list] = {}
            for d in ret.docs:
                idx.setdefault(d.get("url") or "", []).append(d)
            self._url_index = idx
            self._url_index_ver = self.index_version
            cache = idx
        exclude_ids = exclude_ids or set()
        out = [d for d in cache.get(url, [])
               if d.get("id") not in exclude_ids
               and abs(int(d.get("chunk_index") or 0) - ci) <= radius]
        out.sort(key=lambda d: abs(int(d.get("chunk_index") or 0) - ci))
        return out

    # ---------------- 运维 ----------------
    async def reload(self):
        """重建索引后热替换（旧引用仍然服务到替换完成）。"""
        def _do():
            with self._lock:
                self._retriever = None
            return self._load()
        return await asyncio.get_running_loop().run_in_executor(self._executor, _do)

    @property
    def ready(self) -> bool:
        return self._retriever is not None

    def status(self) -> dict:
        return {
            "ready": self.ready,
            "index_size": self.index_size,
            "index_version": self.index_version,
            "dense_ok": self.dense_enabled,
            "index_dir": str(self.settings.index_dir),
            "error": self.error,
        }

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
        self._retriever = None
