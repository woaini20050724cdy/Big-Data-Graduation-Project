# -*- coding: utf-8 -*-
"""对话会话与轮次持久化（SQLite + WAL）。

由 ``src/conversation.py`` 迁移而来，表结构与函数语义保持不变，只做**增量迁移**：
``PRAGMA user_version`` 1 → 2，给 ``turns`` 增加四个耗时/后端字段：
``retrieval_ms`` / ``first_token_ms`` / ``decode_ms`` / ``backend``。

连接路径仍读 ``config.CONV_DB_PATH``（服务启动时由 settings 回写），
因此旧 GUI 与新服务共用同一个 ``runtime/conversations.db``。
"""
import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime

import config

_LOCK = threading.Lock()
_CONN = None


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _conn():
    global _CONN
    if _CONN is None:
        path = config.CONV_DB_PATH
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        _CONN = sqlite3.connect(path, check_same_thread=False)
        _CONN.row_factory = sqlite3.Row
        _CONN.execute("PRAGMA journal_mode=WAL")
        _CONN.execute("PRAGMA foreign_keys=ON")
        _migrate(_CONN)
    return _CONN


def _migrate(conn):
    ver = conn.execute("PRAGMA user_version").fetchone()[0]
    if ver < 1:
        with conn:
            conn.executescript("""
            CREATE TABLE IF NOT EXISTS conversations (
              id          TEXT PRIMARY KEY,
              title       TEXT NOT NULL DEFAULT '新对话',
              created_at  TEXT NOT NULL,
              updated_at  TEXT NOT NULL,
              turn_count  INTEGER NOT NULL DEFAULT 0,
              status      TEXT NOT NULL DEFAULT 'active'
            );
            CREATE TABLE IF NOT EXISTS turns (
              id              TEXT PRIMARY KEY,
              conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
              seq             INTEGER NOT NULL,
              question        TEXT NOT NULL,
              answer          TEXT NOT NULL DEFAULT '',
              sources_json    TEXT NOT NULL DEFAULT '[]',
              insufficient    INTEGER NOT NULL DEFAULT 0,
              faithful        INTEGER NOT NULL DEFAULT 1,
              extractive      INTEGER NOT NULL DEFAULT 0,
              top_score       REAL,
              elapsed_ms      INTEGER,
              status          TEXT NOT NULL DEFAULT 'done',
              error           TEXT,
              parent_id       TEXT,
              created_at      TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_turns_conv_seq ON turns(conversation_id, seq);
            """)
            conn.execute("PRAGMA user_version = 1")
            ver = 1
    if ver < 2:
        # 增量：分阶段耗时与生效后端，便于延迟追溯
        existing = {r["name"] for r in conn.execute("PRAGMA table_info(turns)")}
        with conn:
            for col, ddl in (("retrieval_ms", "INTEGER"), ("first_token_ms", "INTEGER"),
                             ("decode_ms", "INTEGER"), ("backend", "TEXT")):
                if col not in existing:
                    conn.execute(f"ALTER TABLE turns ADD COLUMN {col} {ddl}")
            conn.execute("PRAGMA user_version = 2")
            ver = 2
    if ver < 3:
        # 增量：路由可观测性（意图 / 回答路径 / 门控结果），线上复盘直接可查
        existing = {r["name"] for r in conn.execute("PRAGMA table_info(turns)")}
        with conn:
            for col, ddl in (("intent", "TEXT"), ("answer_path", "TEXT"),
                             ("gate_passed", "INTEGER")):
                if col not in existing:
                    conn.execute(f"ALTER TABLE turns ADD COLUMN {col} {ddl}")
            conn.execute("PRAGMA user_version = 3")


def reset_connection():
    """关闭并丢弃当前连接（测试/切换库时使用）。"""
    global _CONN
    with _LOCK:
        if _CONN is not None:
            try:
                _CONN.close()
            except Exception:
                pass
        _CONN = None


# ---------------- ID ----------------
def new_conversation_id():
    return f"conv_{datetime.now().strftime('%Y%m%d')}_{uuid.uuid4().hex[:6]}"


def new_context_id():
    return f"ctx_{datetime.now().strftime('%Y%m%d_%H%M')}_{uuid.uuid4().hex[:8]}"


# ---------------- 会话 ----------------
def list_conversations(limit=None):
    sql = ("SELECT id, title, created_at, updated_at, turn_count, status "
           "FROM conversations WHERE status='active' ORDER BY updated_at DESC")
    if limit:
        sql += f" LIMIT {int(limit)}"
    with _LOCK:
        rows = _conn().execute(sql).fetchall()
    return [dict(r) for r in rows]


def create_conversation(title="新对话"):
    cid = new_conversation_id()
    now = _now()
    with _LOCK:
        with _conn():
            _conn().execute(
                "INSERT INTO conversations(id,title,created_at,updated_at,turn_count,status) "
                "VALUES(?,?,?,?,0,'active')",
                (cid, (title or "新对话")[:80], now, now))
    prune_conversations()
    return cid


def rename_conversation(cid, title):
    title = (title or "").strip() or "新对话"
    with _LOCK:
        with _conn():
            _conn().execute("UPDATE conversations SET title=?, updated_at=? WHERE id=?",
                            (title[:80], _now(), cid))


def _cleanup_export(cid):
    """删除会话时顺带清理其 Markdown 导出文件（尽力而为，失败不影响删库）。"""
    try:
        path = os.path.join(config.CONV_EXPORT_DIR, f"{cid}.md")
        if os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass


def delete_conversation(cid):
    with _LOCK:
        with _conn():
            _conn().execute("DELETE FROM conversations WHERE id=?", (cid,))
    _cleanup_export(cid)


def delete_conversations(cids):
    """批量删除会话（单事务，turns 由外键级联删除）。返回实际删除的会话数。"""
    ids = [c for c in dict.fromkeys(cids or []) if c]
    if not ids:
        return 0
    deleted = 0
    with _LOCK:
        conn = _conn()
        with conn:
            for i in range(0, len(ids), 200):  # 分批，避免超出 SQL 变量上限
                batch = ids[i:i + 200]
                ph = ",".join("?" * len(batch))
                cur = conn.execute(f"DELETE FROM conversations WHERE id IN ({ph})", batch)
                deleted += cur.rowcount
    for cid in ids:
        _cleanup_export(cid)
    return deleted


def clear_conversations():
    """清空全部会话历史（含已归档）。返回删除的会话数。"""
    with _LOCK:
        conn = _conn()
        rows = conn.execute("SELECT id FROM conversations").fetchall()
        with conn:
            conn.execute("DELETE FROM turns")
            conn.execute("DELETE FROM conversations")
    for r in rows:
        _cleanup_export(r["id"])
    return len(rows)


def search_conversations(keyword):
    kw = f"%{(keyword or '').strip()}%"
    with _LOCK:
        rows = _conn().execute(
            "SELECT DISTINCT c.id,c.title,c.turn_count,c.updated_at "
            "FROM conversations c LEFT JOIN turns t ON t.conversation_id=c.id "
            "WHERE c.status='active' AND (c.title LIKE ? OR t.question LIKE ?) "
            "ORDER BY c.updated_at DESC", (kw, kw)).fetchall()
    return [dict(r) for r in rows]


def prune_conversations(max_count=None):
    max_count = max_count or config.MAX_CONVERSATIONS
    with _LOCK:
        conn = _conn()
        rows = conn.execute(
            "SELECT id FROM conversations WHERE status='active' ORDER BY updated_at DESC"
        ).fetchall()
        if len(rows) <= max_count:
            return 0
        old = [r["id"] for r in rows[max_count:]]
        with conn:
            for cid in old:
                conn.execute("UPDATE conversations SET status='archived' WHERE id=?", (cid,))
    return len(old)


# ---------------- 轮次 ----------------
def append_turn(cid, question, context_id=None):
    """插入 pending 轮，返回 seq；达到 MAX_TURNS 上限或会话不存在时返回 None。"""
    context_id = context_id or new_context_id()
    now = _now()
    with _LOCK:
        conn = _conn()
        with conn:
            cnt = conn.execute("SELECT turn_count FROM conversations WHERE id=?", (cid,)).fetchone()
            if cnt is None:
                return None
            if cnt["turn_count"] >= config.MAX_TURNS_PER_CONVERSATION:
                return None
            seq = conn.execute(
                "SELECT COALESCE(MAX(seq),0)+1 FROM turns WHERE conversation_id=?", (cid,)
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO turns(id,conversation_id,seq,question,status,created_at) "
                "VALUES(?,?,?,?,'pending',?)",
                (context_id, cid, seq, question, now))
            conn.execute(
                "UPDATE conversations SET turn_count=turn_count+1, updated_at=? WHERE id=?",
                (now, cid))
    return seq


def finish_turn(context_id, answer, sources=None, insufficient=False, faithful=True,
                extractive=False, top_score=None, elapsed_ms=None, cancelled=False,
                retrieval_ms=None, first_token_ms=None, decode_ms=None, backend=None,
                intent=None, answer_path=None, gate_passed=None):
    status = "cancelled" if cancelled else "done"
    with _LOCK:
        with _conn():
            _conn().execute(
                "UPDATE turns SET answer=?, sources_json=?, insufficient=?, faithful=?, "
                "extractive=?, top_score=?, elapsed_ms=?, status=?, "
                "retrieval_ms=?, first_token_ms=?, decode_ms=?, backend=?, "
                "intent=?, answer_path=?, gate_passed=? WHERE id=?",
                (answer or "", json.dumps(sources or [], ensure_ascii=False),
                 int(bool(insufficient)), int(bool(faithful)), int(bool(extractive)),
                 top_score, elapsed_ms, status,
                 retrieval_ms, first_token_ms, decode_ms, backend,
                 str(intent or ""), str(answer_path or ""),
                 None if gate_passed is None else int(bool(gate_passed)), context_id))


def fail_turn(context_id, error):
    with _LOCK:
        with _conn():
            _conn().execute("UPDATE turns SET status='error', error=? WHERE id=?",
                            (str(error)[:500], context_id))


def supersede_turn(context_id):
    with _LOCK:
        with _conn():
            _conn().execute("UPDATE turns SET status='superseded' WHERE id=?", (context_id,))


def load_turns(cid):
    with _LOCK:
        rows = _conn().execute(
            "SELECT * FROM turns WHERE conversation_id=? ORDER BY seq ASC", (cid,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["sources"] = json.loads(d.pop("sources_json") or "[]")
        except Exception:
            d["sources"] = []
        out.append(d)
    return out


def get_conversation(cid):
    with _LOCK:
        conv = _conn().execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
    return dict(conv) if conv else None


def get_history(cid, max_turns=None):
    """取最近 N 轮（只取 status='done'），返回 [{q,a}] 按时间升序。"""
    max_turns = max_turns or config.MAX_HISTORY_TURNS
    with _LOCK:
        rows = _conn().execute(
            "SELECT question, answer FROM turns "
            "WHERE conversation_id=? AND status='done' ORDER BY seq DESC LIMIT ?",
            (cid, max_turns)).fetchall()
    return [{"q": r["question"], "a": r["answer"]} for r in reversed(rows)]


def export_markdown(cid, path=None):
    conv = get_conversation(cid)
    if conv is None:
        return ""
    turns = load_turns(cid)
    if path is None:
        export_dir = config.CONV_EXPORT_DIR
        # 兼容历史遗留：同名路径若是文件，无法当目录用，改用其旁边的 <name>_exports
        if os.path.isfile(export_dir):
            export_dir = export_dir + "_exports"
        os.makedirs(export_dir, exist_ok=True)
        path = os.path.join(export_dir, f"{cid}.md")
    lines = [f"# {conv['title']}", "",
             f"- 会话：{cid}", f"- 创建：{conv['created_at']}",
             f"- 轮数：{conv['turn_count']}", ""]
    for t in turns:
        if t["status"] not in ("done", "cancelled", "error"):
            continue
        lines.append(f"## 第 {t['seq']} 轮")
        lines.append("")
        lines.append(f"**问**：{t['question']}")
        lines.append("")
        lines.append(f"**答**：{t['answer']}")
        lines.append("")
        if t["sources"]:
            lines.append("**来源**：")
            for s in t["sources"]:
                lines.append(f"- {s.get('title', '')} — {s.get('url', '')}")
            lines.append("")
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return path


def delete_turn(context_id):
    """删除单个轮次（用户清理“已取消/未完成”轮次用），并同步会话轮数。"""
    with _LOCK:
        conn = _conn()
        with conn:
            row = conn.execute("SELECT conversation_id FROM turns WHERE id=?",
                               (context_id,)).fetchone()
            if row is None:
                return False
            cid = row["conversation_id"]
            conn.execute("DELETE FROM turns WHERE id=?", (context_id,))
            conn.execute(
                "UPDATE conversations SET turn_count="
                "(SELECT COUNT(*) FROM turns WHERE conversation_id=?) WHERE id=?",
                (cid, cid))
    return True
