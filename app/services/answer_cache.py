# -*- coding: utf-8 -*-
"""答案缓存：key = 归一化问题 + 索引版本 + 后端 + 知识版本；带 TTL 与 LRU 淘汰。

失效策略（防止“条件/数据变了答案不变”）：
- 索引重建 → ``index_version`` 变化；
- 结构化数据重建 → ``knowledge_version``（由 ``src.structured.data_version`` 提供）变化；
- 后端/模型切换 → key 中的 backend 变化；
- 时间相对问题（今年/最新/目前…）由调用方跳过缓存（见 rag_service）；
- 兜底 TTL：超过 ``ttl_s`` 自动过期，避免长期驻留的旧答案。
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict

SCHEMA = "v2"


def _norm(text: str) -> str:
    return "".join((text or "").split()).lower()


class AnswerCache:
    def __init__(self, maxsize: int = 256, ttl_s: float = 3600.0):
        self.maxsize = maxsize
        self.ttl_s = float(ttl_s or 0.0)
        self._data: OrderedDict[str, dict] = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0
        self.expired = 0

    @staticmethod
    def make_key(question: str, index_version: str, backend: str,
                 knowledge_version: str = "") -> str:
        return (f"{_norm(question)}|{index_version}|{backend}|"
                f"{knowledge_version or ''}|{SCHEMA}")

    def get(self, key: str) -> dict | None:
        with self._lock:
            item = self._data.get(key)
            if item is None:
                self.misses += 1
                return None
            if self.ttl_s and (time.time() - float(item.get("_cached_at", 0))) > self.ttl_s:
                self._data.pop(key, None)
                self.expired += 1
                self.misses += 1
                return None
            self._data.move_to_end(key)
            self.hits += 1
            return item

    def put(self, key: str, value: dict) -> None:
        item = dict(value)
        item["_cached_at"] = time.time()
        with self._lock:
            self._data[key] = item
            self._data.move_to_end(key)
            while len(self._data) > self.maxsize:
                self._data.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def stats(self) -> dict:
        with self._lock:
            return {"size": len(self._data), "hits": self.hits, "misses": self.misses,
                    "expired": self.expired, "ttl_s": self.ttl_s}
