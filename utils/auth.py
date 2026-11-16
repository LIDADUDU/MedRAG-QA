"""P1 登录 / 会话 / 角色（S8 底座，2026-11-16）。

设计约束：
  * 用户与会话存 data/library/library.db（SQLite）；密码 pbkdf2-sha256，不落明文；
  * 会话 token 只在浏览器 HttpOnly Cookie（mg_sid）或 Authorization: Bearer 里传，
    数据库只存 sha256(token)；
  * 两个角色：admin（上传/删除/重建/设置/用户管理）+ user（浏览/搜索/问答）；
  * 强制点在 API 层：require_user → 401，require_admin → 403；
  * 不触碰 QA 链路：本模块不被 utils/orchestrator / doc_retrieval 引用。
"""
import datetime
import hashlib
import hmac
import os
import secrets
import sqlite3
import time

from fastapi import Request  # 依赖函数的类型注解必需（否则 FastAPI 误当查询参数 → 422）

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
DB_PATH = os.path.join(BASE_DIR, "data", "library", "library.db")
COOKIE_NAME = "mg_sid"
SESSION_TTL_HOURS = 24
PBKDF2_ITERS = 210000

# 登录失败节流（进程内，防爆破；不做分布式）
_FAILS = {}
_FAIL_MAX = 5
_FAIL_LOCK_S = 60


def _db():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=8000")
    return conn


def ensure_auth_schema(conn=None):
    own = conn is None
    if own:
        conn = _db()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users(
                user_id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user' CHECK(role IN ('admin','user')),
                status TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL,
                last_login_at TEXT
            );
            CREATE TABLE IF NOT EXISTS sessions(
                sid_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                expires_at REAL NOT NULL,
                last_seen_at REAL
            );
            """
        )
        conn.commit()
    finally:
        if own:
            conn.close()


def hash_password(pw):
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), bytes.fromhex(salt), PBKDF2_ITERS)
    return "pbkdf2_sha256$%d$%s$%s" % (PBKDF2_ITERS, salt, dk.hex())


def verify_password(pw, stored):
    try:
        algo, iters, salt, hx = (stored or "").split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), bytes.fromhex(salt), int(iters))
        return hmac.compare_digest(dk.hex(), hx)
    except (ValueError, TypeError):
        return False


def _throttled(username):
    st = _FAILS.get(username)
    if not st:
        return False
    fails, until = st
    return time.time() < until


def _record_fail(username):
    fails, _ = _FAILS.get(username, (0, 0.0))
    fails += 1
    until = time.time() + (_FAIL_LOCK_S if fails >= _FAIL_MAX else 0)
    _FAILS[username] = (fails, until)
    return fails


def authenticate(username, password):
    """成功返回 users 行 dict，失败 None（含节流）。"""
    username = (username or "").strip()
    if not username or not password:
        return None
    if _throttled(username):
        return None
    ensure_auth_schema()
    with _db() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE username=? AND status='active'", (username,)
        ).fetchone()
    if row is None or not verify_password(password, row["password_hash"]):
        _record_fail(username)
        return None
    _FAILS.pop(username, None)
    with _db() as conn:
        conn.execute(
            "UPDATE users SET last_login_at=? WHERE user_id=?",
            (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), row["user_id"]),
        )
        conn.commit()
    return dict(row)


def create_session(user_id, ttl_hours=SESSION_TTL_HOURS):
    """返回原始 token（只此一次给调用方），库内存 sha256。"""
    token = secrets.token_urlsafe(32)
    sid_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    now = time.time()
    with _db() as conn:
        conn.execute(
            "INSERT INTO sessions(sid_hash,user_id,created_at,expires_at,last_seen_at) VALUES(?,?,?,?,?)",
            (sid_hash, user_id, datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
             now + ttl_hours * 3600.0, now),
        )
        conn.commit()
    return token


def get_session_user(token):
    if not token:
        return None
    sid_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    now = time.time()
    with _db() as conn:
        row = conn.execute(
            "SELECT u.* FROM sessions s JOIN users u ON u.user_id=s.user_id "
            "WHERE s.sid_hash=? AND s.expires_at>? AND u.status='active'",
            (sid_hash, now),
        ).fetchone()
        if row is None:
            return None
        conn.execute("UPDATE sessions SET last_seen_at=? WHERE sid_hash=?", (now, sid_hash))
        conn.commit()
    return dict(row)


def destroy_session(token):
    if not token:
        return
    sid_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with _db() as conn:
        conn.execute("DELETE FROM sessions WHERE sid_hash=?", (sid_hash,))
        conn.commit()


def get_request_token(request):
    tok = request.cookies.get(COOKIE_NAME, "")
    if not tok:
        authz = request.headers.get("authorization") or ""
        if authz[:7].lower() == "bearer ":
            tok = authz[7:].strip()
    return tok


def _unauthorized(detail="not authenticated"):
    from fastapi import HTTPException
    return HTTPException(status_code=401, detail=detail)


def _forbidden(detail="admin required"):
    from fastapi import HTTPException
    return HTTPException(status_code=403, detail=detail)


def require_user(request: Request):
    """FastAPI 依赖：任意登录用户。"""
    user = get_session_user(get_request_token(request))
    if user is None:
        raise _unauthorized()
    return user


def require_admin(request: Request):
    """FastAPI 依赖：仅 admin。"""
    user = get_session_user(get_request_token(request))
    if user is None:
        raise _unauthorized()
    if user.get("role") != "admin":
        raise _forbidden()
    return user
