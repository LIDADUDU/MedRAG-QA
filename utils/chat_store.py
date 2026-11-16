# -*- coding: utf-8 -*-
"""S8-P4：用户对话持久化（chat_messages 表，与 auth 同库 library.db）。

仅存登录用户的真实问答（欢迎语不入库、匿名不入库）；text 为问答正文，
meta 为 JSON（/qa 响应全字典：knowledges / traceability / review 等渲染字段），
刷新后按原样重建折叠卡。每用户保留最近 MAX_KEEP 条，防膨胀。
独立于 qa_log.jsonl（评测/审计口径不动）。
"""
import json
import sqlite3
import time

from .auth import DB_PATH

MAX_KEEP = 500   # 每用户保留上限（超出删最旧）
MAX_LIMIT = 500  # 单次读取上限


def _db():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_chat_schema():
    with _db() as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS chat_messages (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   user_id INTEGER NOT NULL,
                   role TEXT NOT NULL,
                   text TEXT NOT NULL DEFAULT '',
                   meta TEXT,
                   created_at REAL NOT NULL
               )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_chat_user ON chat_messages(user_id, id)"
        )
        conn.commit()


def append_message(user_id, role, text, meta=None):
    ensure_chat_schema()
    with _db() as conn:
        conn.execute(
            "INSERT INTO chat_messages(user_id, role, text, meta, created_at) VALUES(?,?,?,?,?)",
            (user_id, role, text or "",
             json.dumps(meta, ensure_ascii=False) if meta is not None else None,
             time.time()),
        )
        conn.execute(
            "DELETE FROM chat_messages WHERE user_id=? AND id NOT IN "
            "(SELECT id FROM chat_messages WHERE user_id=? ORDER BY id DESC LIMIT ?)",
            (user_id, user_id, MAX_KEEP),
        )
        conn.commit()


def list_messages(user_id, limit=200):
    ensure_chat_schema()
    limit = max(1, min(int(limit or 200), MAX_LIMIT))
    with _db() as conn:
        rows = conn.execute(
            "SELECT role, text, meta, created_at FROM chat_messages "
            "WHERE user_id=? ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
    out = []
    for r in reversed(rows):  # 时间正序
        meta = None
        if r["meta"]:
            try:
                meta = json.loads(r["meta"])
            except ValueError:
                meta = None
        out.append({"role": r["role"], "text": r["text"], "meta": meta,
                    "ts": r["created_at"]})
    return out


def clear_messages(user_id):
    ensure_chat_schema()
    with _db() as conn:
        n = conn.execute(
            "DELETE FROM chat_messages WHERE user_id=?", (user_id,)
        ).rowcount
        conn.commit()
    return n
