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
                last_login_at TEXT,
                avatar_path TEXT,
                must_change_password INTEGER NOT NULL DEFAULT 0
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
        # P3 迁移：旧库补列（幂等；新库 CREATE TABLE 已含）
        for ddl in (
            "ALTER TABLE users ADD COLUMN avatar_path TEXT",
            "ALTER TABLE users ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0",
        ):
            try:
                conn.execute(ddl)
            except sqlite3.OperationalError:
                pass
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


# ---------------------------------------------------------------------------
# P3 治理（2026-11-16）：用户管理 / 改密（互踢）/ 首登强制改密 / 头像 / 匿名可读。
# 见 data/eval/system_auth_db_design.md §5-6。
# ---------------------------------------------------------------------------
MIN_PASSWORD_LEN = 6


def require_read(request: Request):
    """P3：可读依赖——settings.allow_anonymous 开时放行匿名（浏览/搜索/问答面），
    否则等同 require_user。PDF 下载不走本依赖（匿名永不给全文）。"""
    user = get_session_user(get_request_token(request))
    if user is not None:
        return user
    try:
        from . import governance as gov
        if gov.get_overrides().get("allow_anonymous"):
            return None
    except Exception:  # noqa: BLE001
        pass
    raise _unauthorized()


def list_users():
    ensure_auth_schema()
    with _db() as conn:
        rows = conn.execute(
            "SELECT user_id, username, role, status, created_at, last_login_at, "
            "avatar_path, must_change_password FROM users ORDER BY user_id"
        ).fetchall()
    return [dict(r) for r in rows]


def get_user(user_id):
    ensure_auth_schema()
    with _db() as conn:
        row = conn.execute(
            "SELECT user_id, username, role, status, created_at, last_login_at, "
            "avatar_path, must_change_password FROM users WHERE user_id=?", (user_id,)
        ).fetchone()
    return dict(row) if row else None


def create_user(username, password, role="user", must_change_password=1):
    """创建用户。口令不合规抛 ValueError；重名抛 ValueError。"""
    username = (username or "").strip()
    if not username or len(username) > 64:
        raise ValueError("invalid username")
    if not password or len(password) < MIN_PASSWORD_LEN:
        raise ValueError("password too short (min %d)" % MIN_PASSWORD_LEN)
    if role not in ("admin", "user"):
        raise ValueError("invalid role")
    ensure_auth_schema()
    try:
        with _db() as conn:
            conn.execute(
                "INSERT INTO users(username, password_hash, role, status, created_at, "
                "must_change_password) VALUES(?,?,?,'active',?,?)",
                (username, hash_password(password), role,
                 datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                 1 if must_change_password else 0),
            )
            conn.commit()
            row = conn.execute("SELECT user_id FROM users WHERE username=?", (username,)).fetchone()
    except sqlite3.IntegrityError:
        raise ValueError("username already exists")
    return row["user_id"]


def update_user(user_id, role=None, status=None, must_change_password=None):
    """改角色/启停/强制改密标记。返回是否改动。"""
    sets, args = [], []
    if role is not None:
        if role not in ("admin", "user"):
            raise ValueError("invalid role")
        sets.append("role=?"); args.append(role)
    if status is not None:
        if status not in ("active", "disabled"):
            raise ValueError("invalid status")
        sets.append("status=?"); args.append(status)
    if must_change_password is not None:
        sets.append("must_change_password=?"); args.append(1 if must_change_password else 0)
    if not sets:
        return False
    ensure_auth_schema()
    with _db() as conn:
        cur = conn.execute("UPDATE users SET %s WHERE user_id=?" % ",".join(sets),
                           args + [user_id])
        conn.commit()
        if status == "disabled":
            conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
            conn.commit()
    return cur.rowcount > 0


def delete_user(user_id):
    """删除用户并清其会话。调用方须先做「不删自己/不删最后一个 admin」检查。"""
    ensure_auth_schema()
    with _db() as conn:
        cur = conn.execute("DELETE FROM users WHERE user_id=?", (user_id,))
        conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        conn.commit()
    return cur.rowcount > 0


def count_active_admins(exclude_user_id=None):
    ensure_auth_schema()
    sql = "SELECT COUNT(*) FROM users WHERE role='admin' AND status='active'"
    args = []
    if exclude_user_id is not None:
        sql += " AND user_id<>?"
        args.append(exclude_user_id)
    with _db() as conn:
        return conn.execute(sql, args).fetchone()[0]


def verify_user_password(user_id, password):
    ensure_auth_schema()
    with _db() as conn:
        row = conn.execute("SELECT password_hash FROM users WHERE user_id=?", (user_id,)).fetchone()
    return row is not None and verify_password(password, row["password_hash"])


def set_password(user_id, password, clear_flag=True):
    """设新口令（admin 重置 / 改密后半段）。clear_flag=True 清 must_change_password。"""
    if not password or len(password) < MIN_PASSWORD_LEN:
        raise ValueError("password too short (min %d)" % MIN_PASSWORD_LEN)
    ensure_auth_schema()
    with _db() as conn:
        conn.execute(
            "UPDATE users SET password_hash=?%s WHERE user_id=?"
            % (", must_change_password=0" if clear_flag else ""),
            (hash_password(password), user_id),
        )
        conn.commit()


def destroy_user_sessions(user_id, keep_token=None):
    """互踢：清该用户全部会话（可保留当前 token）。返回清掉的条数。"""
    ensure_auth_schema()
    keep_hash = None
    if keep_token:
        keep_hash = hashlib.sha256(keep_token.encode("utf-8")).hexdigest()
    with _db() as conn:
        if keep_hash:
            cur = conn.execute(
                "DELETE FROM sessions WHERE user_id=? AND sid_hash<>?", (user_id, keep_hash))
        else:
            cur = conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        conn.commit()
    return cur.rowcount


def sanitize(user_row):
    """给前端的用户视图（永不带 password_hash）。"""
    if not user_row:
        return None
    keys = ("user_id", "username", "role", "status", "created_at", "last_login_at",
            "must_change_password")
    out = {k: user_row.get(k) for k in keys}
    out["must_change_password"] = bool(out.get("must_change_password"))
    out["has_avatar"] = bool(user_row.get("avatar_path"))
    return out


# ---------------------------------------------------------------------------
# 头像（P3）：data/avatars/{user_id}.{ext}，≤1MB，png/jpeg/webp。
# ---------------------------------------------------------------------------
AVATAR_DIR = os.path.join(BASE_DIR, "data", "avatars")
AVATAR_MAX_BYTES = 1024 * 1024
_AVATAR_TYPES = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}


def save_avatar(user_id, data, content_type):
    """落盘头像，返回相对 URL 路径。非法类型/超限抛 ValueError。"""
    ext = _AVATAR_TYPES.get((content_type or "").split(";")[0].strip().lower())
    if ext is None:
        raise ValueError("unsupported image type (png/jpeg/webp only)")
    if not data or len(data) > AVATAR_MAX_BYTES:
        raise ValueError("image too large (max 1MB)")
    os.makedirs(AVATAR_DIR, exist_ok=True)
    for old in os.listdir(AVATAR_DIR):
        if old.startswith("%d." % int(user_id)):
            try:
                os.remove(os.path.join(AVATAR_DIR, old))
            except OSError:
                pass
    path = os.path.join(AVATAR_DIR, "%d.%s" % (int(user_id), ext))
    with open(path, "wb") as f:
        f.write(data)
    rel = "data/avatars/%d.%s" % (int(user_id), ext)
    ensure_auth_schema()
    with _db() as conn:
        conn.execute("UPDATE users SET avatar_path=? WHERE user_id=?", (rel, user_id))
        conn.commit()
    return rel


def avatar_file(user_id):
    """返回头像绝对路径；无头像/文件缺失返回 None。"""
    ensure_auth_schema()
    with _db() as conn:
        row = conn.execute("SELECT avatar_path FROM users WHERE user_id=?", (user_id,)).fetchone()
    rel = row["avatar_path"] if row else None
    if not rel:
        return None
    path = os.path.join(BASE_DIR, rel)
    return path if os.path.isfile(path) else None
