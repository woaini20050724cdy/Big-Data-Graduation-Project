# -*- coding: utf-8 -*-
"""索引构建中标记：让 ``/api/health`` 与前端知道"索引正在构建中"。

- 构建脚本（``scripts/build_index.py``、``scripts/rebuild_index_incremental.py``）
  启动时写 ``runtime/index_building.lock``，结束时删除；
- 锁文件带 pid / script / started_at；超过 STALE_SECONDS 视为残留锁（脚本异常
  退出没来得及清理），不再当作构建中，避免前端一直挂着提示。
"""
from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager

import config

STALE_SECONDS = 30 * 60


def lock_path() -> str:
    return os.path.join(config.RUNTIME_DIR, "index_building.lock")


def acquire(script: str = "") -> str:
    """写入锁文件（原子替换），返回锁路径。"""
    path = lock_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    payload = {
        "pid": os.getpid(),
        "script": script,
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ts": time.time(),
    }
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    os.replace(tmp, path)
    return path


def release(path: str | None = None) -> None:
    try:
        os.remove(path or lock_path())
    except OSError:
        pass


@contextmanager
def building(script: str = ""):
    """with 语句：进入时置"构建中"，退出（含异常）时清除。"""
    path = acquire(script)
    try:
        yield path
    finally:
        release(path)


def read() -> dict | None:
    """返回有效锁信息；无锁、损坏或过期残留锁返回 None。"""
    path = lock_path()
    try:
        st = os.stat(path)
        if time.time() - st.st_mtime > STALE_SECONDS:
            return None
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return None
        data["age_seconds"] = round(time.time() - st.st_mtime, 1)
        return data
    except (OSError, ValueError):
        return None


def is_building() -> bool:
    return read() is not None
