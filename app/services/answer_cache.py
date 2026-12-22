# -*- coding: utf-8 -*-
"""答案缓存：key = 归一化问题 + index_version + 后端 profile/模型，LRU 淘汰。"""
from __future__ import annotations

import threading
from collections import OrderedDict


def _norm(text: str) -> str:
    return "".join((text or "").split()).lower()


class AnswerCache:
    def __init__(self, maxsize: int = 256):
        self.maxsize = maxsize
        self._data: OrderedDict[str, dict] = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    @staticmethod
    def make_key(question: str, index_version: str, backend: str) -> str:
        return f"{_norm(question)}|{index_version}|{backend}"

    def get(self, key: str) -> dict | None:
        with self._lock:
            item = self._data.get(key)
            if item is None:
                self.misses += 1
                return None
            self._data.move_to_end(key)
            self.hits += 1
            return item

    def put(self, key: str, value: dict) -> None:
        with self._lock:
            self._data[key] = value
            self._data.move_to_end(key)
            while len(self._data) > self.maxsize:
                self._data.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def stats(self) -> dict:
        with self._lock:
            return {"size": len(self._data), "hits": self.hits, "misses": self.misses}
