# -*- coding: utf-8 -*-
"""延迟埋点：每问分阶段耗时追加写入 ``dev/reports/latency.jsonl``。

字段与 SSE ``done`` 事件一致（retrieval_ms / first_token_ms / decode_ms / total_ms），
便于脚本按 P50/P95 做回归门禁（bench/latency.py）。
"""
from __future__ import annotations

import json
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from app.core.settings import get_settings

_LOCK = threading.Lock()
_RECENT: deque[dict] = deque(maxlen=200)


def record_latency(payload: dict[str, Any]) -> None:
    """记录一次问答的耗时；写入失败不影响主流程。"""
    item = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), **payload}
    with _LOCK:
        _RECENT.append(item)
    settings = get_settings()
    if not settings.metrics_enabled:
        return
    try:
        path = Path(settings.metrics_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with _LOCK, open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")
    except Exception:
        pass


def recent_latency(limit: int = 20) -> list[dict]:
    with _LOCK:
        return list(_RECENT)[-limit:]
