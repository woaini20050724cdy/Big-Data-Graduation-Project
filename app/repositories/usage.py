# -*- coding: utf-8 -*-
"""API 用量账本（SQLite）：按 profile / 日累计调用次数与 token。

用于免费额度守门（``NJUPT_FREE_TIER_STOP``）与 ``/admin`` 的额度展示，
不参与问答主链路的一致性要求，因此独立连接、独立写锁。
"""
from __future__ import annotations

import sqlite3
import threading
from datetime import date
from pathlib import Path


class UsageLedger:
    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None

    def _c(self) -> sqlite3.Connection:
        if self._conn is None:
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.db_path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            with conn:
                conn.execute("""
                CREATE TABLE IF NOT EXISTS usage (
                  profile           TEXT NOT NULL,
                  day               TEXT NOT NULL,
                  calls             INTEGER NOT NULL DEFAULT 0,
                  prompt_tokens     INTEGER NOT NULL DEFAULT 0,
                  completion_tokens INTEGER NOT NULL DEFAULT 0,
                  PRIMARY KEY (profile, day)
                )""")
            self._conn = conn
        return self._conn

    def record(self, profile: str, prompt_tokens: int = 0, completion_tokens: int = 0,
               calls: int = 1) -> None:
        day = date.today().isoformat()
        with self._lock:
            conn = self._c()
            with conn:
                conn.execute(
                    "INSERT INTO usage(profile,day,calls,prompt_tokens,completion_tokens) "
                    "VALUES(?,?,?,?,?) ON CONFLICT(profile,day) DO UPDATE SET "
                    "calls=calls+excluded.calls, "
                    "prompt_tokens=prompt_tokens+excluded.prompt_tokens, "
                    "completion_tokens=completion_tokens+excluded.completion_tokens",
                    (profile, day, calls, int(prompt_tokens), int(completion_tokens)))

    def daily(self, profile: str, day: str | None = None) -> dict:
        day = day or date.today().isoformat()
        with self._lock:
            row = self._c().execute(
                "SELECT calls,prompt_tokens,completion_tokens FROM usage "
                "WHERE profile=? AND day=?", (profile, day)).fetchone()
        if row is None:
            return {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
        return dict(row)

    def total_tokens(self, profile: str) -> int:
        with self._lock:
            row = self._c().execute(
                "SELECT COALESCE(SUM(prompt_tokens+completion_tokens),0) AS t "
                "FROM usage WHERE profile=?", (profile,)).fetchone()
        return int(row["t"] or 0)

    def snapshot(self) -> list[dict]:
        with self._lock:
            rows = self._c().execute(
                "SELECT profile,day,calls,prompt_tokens,completion_tokens "
                "FROM usage ORDER BY day DESC, profile ASC").fetchall()
        return [dict(r) for r in rows]

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:
                    pass
            self._conn = None
