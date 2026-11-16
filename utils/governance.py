"""P3 治理（S8，2026-11-16）：设置表 + 审计日志 + 备份策略。

设计约束（data/eval/system_auth_db_design.md §5-6）：
  * settings 表 = admin 可设项的运行时覆盖层，优先级 DEFAULTS ← YAML ← settings 表。
    **空表时所有取值与现行完全一致**（ext off 101 题 hit_chunk 逐题零漂移硬门槛依赖这一点）；
  * 锁死项（seed/temp/切段口径/GL 编号/净化评测集）永不进表，写入直接 400；
  * rewrite_enabled / rewrite_llm_enabled 按设计稿锁评测 profile，只读展示不可写；
  * audit_log 只追加；登录/改密/用户增删改/上传/删除/purge/重建/改设置全量留痕；
  * 备份 = SQLite backup API + PDF 归档 tar.gz，保留最近 BACKUP_KEEP 份；
    每日至多自动一次（后台线程整点检查），全部失败安全（不拖垮主服务）。
  * 依赖方向：doc_retrieval → 本模块（get_overrides 单向）；本模块不 import QA 链。
"""
import datetime
import os
import sqlite3
import threading
import time

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
DB_PATH = os.path.join(BASE_DIR, "data", "library", "library.db")
BACKUP_DIR = os.path.join(BASE_DIR, "data", "backups")
BACKUP_KEEP = 7
PDF_DIR = os.path.join(BASE_DIR, "data", "library", "pdfs")

# 可设白名单：key -> (类型, 校验)。不在白名单 = 锁死/未知，写入拒绝。
def _as_bool(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, int) and v in (0, 1):
        return bool(v)
    if isinstance(v, str) and v.strip().lower() in ("true", "false"):
        return v.strip().lower() == "true"
    raise ValueError("not a boolean")


def _as_int(lo, hi):
    def f(v):
        n = int(v)
        if n < lo or n > hi:
            raise ValueError("out of range [%d,%d]" % (lo, hi))
        return n
    return f


ALLOWED_SETTINGS = {
    "ext_enabled": _as_bool,
    "doc_ref_count": _as_int(1, 10),   # S8-P6：参考依据条数（覆盖 per-intent top_k）
    "doc_quota_gl": _as_int(0, 20),    # 内部保留（LB 不挤占 GL），面板不展示
    "doc_quota_lb": _as_int(0, 20),
    "index_auto_refresh": _as_bool,
    "upload_max_mb": _as_int(1, 500),
    "session_ttl_hours": _as_int(1, 720),
    "allow_anonymous": _as_bool,
}
# 面板只读（锁评测 profile，见设计稿 §5）
READONLY_KEYS = ("rewrite_enabled", "rewrite_llm_enabled")

# ---------------------------------------------------------------------------
# schema / 连接
# ---------------------------------------------------------------------------
def _db():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=8000")
    return conn


def ensure_gov_schema(conn=None):
    own = conn is None
    if own:
        conn = _db()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings(
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                updated_by TEXT
            );
            CREATE TABLE IF NOT EXISTS audit_log(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                actor TEXT,
                action TEXT NOT NULL,
                target TEXT,
                detail TEXT,
                ip TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts);
            CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_log(action);
            """
        )
        conn.commit()
    finally:
        if own:
            conn.close()


# ---------------------------------------------------------------------------
# 设置读写（覆盖层）
# ---------------------------------------------------------------------------
_ov_lock = threading.Lock()
_ov_cache = {"t": 0.0, "data": {}}
_OV_TTL_S = 3.0  # 热切换延迟 ≤3s；set_settings 主动失效


def get_overrides():
    """settings 表 → {key: typed_value}。空表 = {} = 现行为零漂移。"""
    now = time.time()
    with _ov_lock:
        if now - _ov_cache["t"] < _OV_TTL_S:
            return dict(_ov_cache["data"])
    out = {}
    try:
        ensure_gov_schema()
        with _db() as conn:
            for r in conn.execute("SELECT k, v FROM settings"):
                caster = ALLOWED_SETTINGS.get(r["k"])
                if caster is None:
                    continue
                try:
                    out[r["k"]] = caster(r["v"])
                except (ValueError, TypeError):
                    continue
    except sqlite3.Error:
        return {}  # 库故障 fail-safe：不过滤、不覆盖
    with _ov_lock:
        _ov_cache["t"] = now
        _ov_cache["data"] = dict(out)
    return out


def set_settings(pairs, actor=None, ip=None):
    """写入可设项。全部校验通过才落库（原子换）；锁死项/未知键抛 ValueError。"""
    clean = {}
    for k, v in (pairs or {}).items():
        caster = ALLOWED_SETTINGS.get(k)
        if caster is None:
            raise ValueError("locked or unknown setting: %s" % k)
        try:
            clean[k] = caster(v)
        except (ValueError, TypeError) as e:
            raise ValueError("bad value for %s: %s" % (k, e))
    if not clean:
        return {}
    ensure_gov_schema()
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _db() as conn:
        for k, v in clean.items():
            conn.execute(
                "INSERT INTO settings(k,v,updated_at,updated_by) VALUES(?,?,?,?) "
                "ON CONFLICT(k) DO UPDATE SET v=excluded.v, updated_at=excluded.updated_at, "
                "updated_by=excluded.updated_by",
                (k, repr(v) if isinstance(v, bool) else str(v), now, actor),
            )
        conn.commit()
    with _ov_lock:
        _ov_cache["t"] = 0.0  # 失效缓存，立即生效
    audit("settings.update", target=",".join(sorted(clean)), detail=repr(clean),
          actor=actor, ip=ip)
    return clean


# 系统键默认值（不在 doc_retrieval.DEFAULTS 里）
SYSTEM_DEFAULTS = {"upload_max_mb": 80, "session_ttl_hours": 24, "allow_anonymous": False}


def get_setting_sources():
    """面板用：每项的当前值 + 来源（settings/yaml/default/profile）。只读项给运行值。"""
    overrides = get_overrides()
    yaml_doc = {}
    try:
        from .routing_config import get_doc_retrieval
        yaml_doc = get_doc_retrieval() or {}
    except Exception:  # noqa: BLE001
        yaml_doc = {}
    items = []
    for k in ALLOWED_SETTINGS:
        if k in overrides:
            val, src = overrides[k], "settings"
        elif k in SYSTEM_DEFAULTS:
            val, src = SYSTEM_DEFAULTS[k], "default"
        else:
            from .doc_retrieval import DEFAULTS, effective_settings
            if k in yaml_doc and yaml_doc.get(k) is not None:
                val, src = effective_settings().get(k), "yaml"
            else:
                val, src = DEFAULTS.get(k), "default"
        items.append({"key": k, "value": val, "source": src, "readonly": False})
    try:
        from .doc_retrieval import effective_settings
        run = effective_settings()
    except Exception:  # noqa: BLE001
        run = {}
    for k in READONLY_KEYS:
        items.append({"key": k, "value": run.get(k), "source": "profile", "readonly": True})
    return items


# ---------------------------------------------------------------------------
# 审计日志（只追加）
# ---------------------------------------------------------------------------
def audit(action, target=None, detail=None, actor=None, ip=None):
    try:
        ensure_gov_schema()
        with _db() as conn:
            conn.execute(
                "INSERT INTO audit_log(ts,actor,action,target,detail,ip) VALUES(?,?,?,?,?,?)",
                (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                 actor, action, target, detail, ip),
            )
            conn.commit()
    except sqlite3.Error:
        pass  # 审计失败不阻断业务（fail-safe 与「不拖垮主服务」一致）


def list_audit(limit=100, offset=0, action=None, actor=None):
    ensure_gov_schema()
    limit = max(1, min(int(limit), 500))
    offset = max(0, int(offset))
    sql = "SELECT * FROM audit_log"
    conds, args = [], []
    if action:
        conds.append("action=?"); args.append(action)
    if actor:
        conds.append("actor=?"); args.append(actor)
    if conds:
        sql += " WHERE " + " AND ".join(conds)
    sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
    args += [limit, offset]
    with _db() as conn:
        rows = conn.execute(sql, args).fetchall()
        total = conn.execute(
            "SELECT COUNT(*) FROM audit_log" + (" WHERE " + " AND ".join(conds) if conds else ""),
            args[:-2],
        ).fetchone()[0]
    return {"total": total, "items": [dict(r) for r in rows]}


# ---------------------------------------------------------------------------
# 备份（SQLite backup API + PDF 归档；保留最近 BACKUP_KEEP 份）
# ---------------------------------------------------------------------------
def run_backup(actor=None, ip=None, auto=False):
    """一次备份：library.db → backups/library_<ts>.db + pdfs_<ts>.tar.gz。"""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    db_out = os.path.join(BACKUP_DIR, "library_%s.db" % ts)
    pdf_out = os.path.join(BACKUP_DIR, "pdfs_%s.tar.gz" % ts)
    ensure_gov_schema()
    src = _db()
    dst = sqlite3.connect(db_out)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    pdf_n = 0
    if os.path.isdir(PDF_DIR):
        import tarfile
        with tarfile.open(pdf_out, "w:gz") as tar:
            for name in sorted(os.listdir(PDF_DIR)):
                p = os.path.join(PDF_DIR, name)
                if os.path.isfile(p):
                    tar.add(p, arcname="pdfs/" + name)
                    pdf_n += 1
    else:
        pdf_out = None
    pruned = _prune_backups()
    audit("backup.run", target=ts,
          detail="auto" if auto else "manual", actor=actor, ip=ip)
    return {"ok": True, "ts": ts, "db": os.path.basename(db_out),
            "pdfs": os.path.basename(pdf_out) if pdf_out else None,
            "n_pdfs": pdf_n, "pruned": pruned}


def _prune_backups():
    """按前缀保留最近 BACKUP_KEEP 份。"""
    pruned = 0
    for prefix in ("library_", "pdfs_"):
        files = sorted(
            (f for f in os.listdir(BACKUP_DIR) if f.startswith(prefix)),
            reverse=True,
        )
        for f in files[BACKUP_KEEP:]:
            try:
                os.remove(os.path.join(BACKUP_DIR, f))
                pruned += 1
            except OSError:
                pass
    return pruned


def list_backups():
    if not os.path.isdir(BACKUP_DIR):
        return []
    out = []
    for f in sorted(os.listdir(BACKUP_DIR), reverse=True):
        p = os.path.join(BACKUP_DIR, f)
        if os.path.isfile(p):
            out.append({"name": f, "size": os.path.getsize(p),
                        "mtime": datetime.datetime.fromtimestamp(os.path.getmtime(p))
                        .strftime("%Y-%m-%d %H:%M:%S")})
    return out


_scheduler_state = {"started": False}


def start_backup_scheduler():
    """每日至多一次自动备份（进程内守护线程，整点检查；失败安全）。"""
    if _scheduler_state["started"]:
        return
    _scheduler_state["started"] = True

    def _loop():
        last_day = None
        while True:
            try:
                today = datetime.date.today().isoformat()
                if today != last_day:
                    # 首轮（进程刚起）若今日已有备份则不重复
                    ts_today = datetime.datetime.now().strftime("%Y%m%d")
                    have = any(f.startswith("library_" + ts_today)
                               for f in os.listdir(BACKUP_DIR)) if os.path.isdir(BACKUP_DIR) else False
                    if not have:
                        run_backup(actor="system", auto=True)
                    last_day = today
            except Exception:  # noqa: BLE001
                pass
            time.sleep(3600)

    t = threading.Thread(target=_loop, daemon=True, name="p3-backup-scheduler")
    t.start()
