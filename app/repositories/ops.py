# -*- coding: utf-8 -*-
"""运维与评估元数据（同一 SQLite 库，独立连接 + 写锁）。

四张表（方案 §9）：
``feedback`` 单条回答反馈、``eval_runs`` 评估批次、``eval_cases`` 逐题结果
（支持断点续跑）、``jobs`` 长任务（采集 / 建索引 / 评估）状态与日志尾。

与 ``conversation`` 仓储共用 ``config.CONV_DB_PATH``，但只做增量建表，
不触碰旧表结构，因此新旧路径可同时读写（WAL）。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime

import config

_LOCK = threading.Lock()
_CONN: sqlite3.Connection | None = None


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _conn() -> sqlite3.Connection:
    global _CONN
    if _CONN is None:
        import os

        path = config.CONV_DB_PATH
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        conn = sqlite3.connect(path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        with conn:
            conn.executescript("""
            CREATE TABLE IF NOT EXISTS feedback (
              id          INTEGER PRIMARY KEY AUTOINCREMENT,
              turn_id     TEXT NOT NULL,
              rating      INTEGER NOT NULL,
              comment     TEXT NOT NULL DEFAULT '',
              created_at  TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS eval_runs (
              id            TEXT PRIMARY KEY,
              testset       TEXT NOT NULL,
              params_json   TEXT NOT NULL DEFAULT '{}',
              summary_json  TEXT NOT NULL DEFAULT '{}',
              model         TEXT,
              index_version TEXT,
              status        TEXT NOT NULL DEFAULT 'running',
              created_at    TEXT NOT NULL,
              finished_at   TEXT
            );
            CREATE TABLE IF NOT EXISTS eval_cases (
              run_id       TEXT NOT NULL,
              seq          INTEGER NOT NULL,
              question     TEXT NOT NULL,
              gold         TEXT NOT NULL DEFAULT '',
              answer       TEXT NOT NULL DEFAULT '',
              metrics_json TEXT NOT NULL DEFAULT '{}',
              elapsed_ms   INTEGER,
              sources_json TEXT NOT NULL DEFAULT '[]',
              PRIMARY KEY (run_id, seq)
            );
            CREATE TABLE IF NOT EXISTS jobs (
              id           TEXT PRIMARY KEY,
              kind         TEXT NOT NULL,
              status       TEXT NOT NULL DEFAULT 'pending',
              progress     REAL NOT NULL DEFAULT 0,
              params_json  TEXT NOT NULL DEFAULT '{}',
              log_tail     TEXT NOT NULL DEFAULT '',
              result_json  TEXT,
              error        TEXT,
              started_at   TEXT,
              finished_at  TEXT
            );
            """)
        _CONN = conn
    return _CONN


def reset_connection() -> None:
    global _CONN
    with _LOCK:
        if _CONN is not None:
            try:
                _CONN.close()
            except Exception:
                pass
        _CONN = None


def _dumps(obj) -> str:
    return json.dumps(obj or {}, ensure_ascii=False)


# ---------------- 反馈 ----------------
def add_feedback(turn_id: str, rating: int, comment: str = "") -> dict:
    now = _now()
    with _LOCK:
        with _conn() as conn:
            cur = conn.execute(
                "INSERT INTO feedback(turn_id, rating, comment, created_at) VALUES(?,?,?,?)",
                (turn_id, int(rating), (comment or "")[:500], now))
            fid = cur.lastrowid
    return {"id": fid, "turn_id": turn_id, "rating": int(rating),
            "comment": comment or "", "created_at": now}


def list_feedback(limit: int = 50) -> list[dict]:
    with _LOCK:
        rows = _conn().execute(
            "SELECT * FROM feedback ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
    return [dict(r) for r in rows]


# ---------------- 评估 ----------------
def create_eval_run(testset: str, params: dict, model: str, index_version: str) -> str:
    run_id = f"eval_{datetime.now().strftime('%Y%m%d_%H%M')}_{uuid.uuid4().hex[:6]}"
    with _LOCK:
        with _conn() as conn:
            conn.execute(
                "INSERT INTO eval_runs(id,testset,params_json,model,index_version,status,created_at) "
                "VALUES(?,?,?,?,?,'running',?)",
                (run_id, testset, _dumps(params), model, index_version, _now()))
    return run_id


def update_eval_run(run_id: str, *, status: str | None = None, summary: dict | None = None,
                    finished: bool = False) -> None:
    sets, args = [], []
    if status:
        sets.append("status=?")
        args.append(status)
    if summary is not None:
        sets.append("summary_json=?")
        args.append(_dumps(summary))
    if finished:
        sets.append("finished_at=?")
        args.append(_now())
    if not sets:
        return
    args.append(run_id)
    with _LOCK:
        with _conn() as conn:
            conn.execute(f"UPDATE eval_runs SET {', '.join(sets)} WHERE id=?", args)


def add_eval_case(run_id: str, seq: int, question: str, gold: str, answer: str,
                  metrics: dict, elapsed_ms: int | None, sources: list[dict]) -> None:
    with _LOCK:
        with _conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO eval_cases(run_id,seq,question,gold,answer,"
                "metrics_json,elapsed_ms,sources_json) VALUES(?,?,?,?,?,?,?,?)",
                (run_id, int(seq), question, gold, answer, _dumps(metrics),
                 elapsed_ms, _dumps(sources)))
    # 中断后续跑：已完成的题不再重复消耗额度


def list_eval_runs(limit: int = 30) -> list[dict]:
    with _LOCK:
        rows = _conn().execute(
            "SELECT * FROM eval_runs ORDER BY created_at DESC LIMIT ?", (int(limit),)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["params"] = _loads(d.pop("params_json"))
        d["summary"] = _loads(d.pop("summary_json"))
        out.append(d)
    return out


def get_eval_run(run_id: str) -> dict | None:
    with _LOCK:
        row = _conn().execute("SELECT * FROM eval_runs WHERE id=?", (run_id,)).fetchone()
    if row is None:
        return None
    d = dict(row)
    d["params"] = _loads(d.pop("params_json"))
    d["summary"] = _loads(d.pop("summary_json"))
    return d


def list_eval_cases(run_id: str) -> list[dict]:
    with _LOCK:
        rows = _conn().execute(
            "SELECT * FROM eval_cases WHERE run_id=? ORDER BY seq ASC", (run_id,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["metrics"] = _loads(d.pop("metrics_json"))
        d["sources"] = _loads(d.pop("sources_json"), default=[])
        out.append(d)
    return out


def eval_case_seqs(run_id: str) -> set[int]:
    with _LOCK:
        rows = _conn().execute(
            "SELECT seq FROM eval_cases WHERE run_id=?", (run_id,)).fetchall()
    return {int(r["seq"]) for r in rows}


def _loads(raw, default=None):
    try:
        return json.loads(raw) if raw else (default if default is not None else {})
    except Exception:
        return default if default is not None else {}


# ---------------- 长任务 ----------------
def create_job(kind: str, params: dict | None = None) -> str:
    job_id = f"job_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    with _LOCK:
        with _conn() as conn:
            conn.execute(
                "INSERT INTO jobs(id,kind,status,progress,params_json,started_at) "
                "VALUES(?,?,'pending',0,?,?)", (job_id, kind, _dumps(params), _now()))
    return job_id


def update_job(job_id: str, *, status: str | None = None, progress: float | None = None,
               log_tail: str | None = None, result: dict | None = None,
               error: str | None = None, finished: bool = False) -> None:
    sets, args = [], []
    if status:
        sets.append("status=?")
        args.append(status)
    if progress is not None:
        sets.append("progress=?")
        args.append(float(progress))
    if log_tail is not None:
        sets.append("log_tail=?")
        args.append(log_tail[-8000:])
    if result is not None:
        sets.append("result_json=?")
        args.append(_dumps(result))
    if error is not None:
        sets.append("error=?")
        args.append(str(error)[:800])
    if finished:
        sets.append("finished_at=?")
        args.append(_now())
    if not sets:
        return
    args.append(job_id)
    with _LOCK:
        with _conn() as conn:
            conn.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE id=?", args)


def get_job(job_id: str) -> dict | None:
    with _LOCK:
        row = _conn().execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if row is None:
        return None
    d = dict(row)
    d["params"] = _loads(d.pop("params_json"))
    d["result"] = _loads(d.pop("result_json"), default=None)
    return d


def list_jobs(limit: int = 20) -> list[dict]:
    with _LOCK:
        rows = _conn().execute(
            "SELECT id,kind,status,progress,started_at,finished_at,error "
            "FROM jobs ORDER BY started_at DESC LIMIT ?", (int(limit),)).fetchall()
    return [dict(r) for r in rows]


def running_job(kind: str | None = None) -> dict | None:
    sql = "SELECT * FROM jobs WHERE status IN ('pending','running')"
    args: list = []
    if kind:
        sql += " AND kind=?"
        args.append(kind)
    sql += " ORDER BY started_at DESC LIMIT 1"
    with _LOCK:
        row = _conn().execute(sql, args).fetchone()
    return dict(row) if row else None
