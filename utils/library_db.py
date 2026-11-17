"""P1 文档库 SQLite 投影（S8 底座，2026-11-16）。

架构决策（见 S8 设计稿）：
  * JSONL（catalog.json / chunks.jsonl）仍是写入事实源——library_ingest.py 一行不改，
    976/11,670 切段口径与 chunk_id 机制零风险；
  * SQLite 是「读投影 + 状态层」：docs/chunks 存全保真 JSON 列（doc_meta/chunk_meta），
    重建缓存时逐字节还原，另存检索列（text/guideline/...）与 status 软删标记；
  * 同步策略：JSONL mtime 变化 → 增量 upsert（新 doc 追加、已有 doc 不覆盖 status）；
  * 双轨回滚：data/library/.store_mode 写 "files" 即回旧文件读路径（需重启生效于
    热更新之外，实际由 mtime 缓存自动切换）。
"""
import json
import os
import sqlite3
import time

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
LIB_DIR = os.path.join(BASE_DIR, "data", "library")
DB_PATH = os.path.join(LIB_DIR, "library.db")
CATALOG_PATH = os.path.join(LIB_DIR, "catalog.json")
CHUNKS_PATH = os.path.join(LIB_DIR, "chunks.jsonl")
MODE_PATH = os.path.join(LIB_DIR, ".store_mode")

# 进程内缓存：与旧 _lib_cache 同结构（catalog dict + chunks list + by_doc）
_cache = {"stamp": None, "catalog": None, "chunks": [], "by_doc": {}, "error": None}


def _db():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=8000")
    return conn


def ensure_schema(conn=None):
    own = conn is None
    if own:
        conn = _db()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS docs(
                doc_id TEXT PRIMARY KEY,
                guideline TEXT, sha256 TEXT, n_pages INTEGER, n_chunks INTEGER,
                file TEXT, source TEXT,
                status TEXT NOT NULL DEFAULT 'active',
                text_damaged INTEGER NOT NULL DEFAULT 0,
                created_at TEXT, updated_at TEXT, uploaded_by TEXT,
                doc_meta TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_docs_sha ON docs(sha256);
            CREATE INDEX IF NOT EXISTS idx_docs_status ON docs(status);
            CREATE TABLE IF NOT EXISTS chunks(
                chunk_id TEXT PRIMARY KEY,
                doc_id TEXT NOT NULL,
                guideline TEXT, pdf TEXT,
                pdf_page INTEGER, pdf_page_end INTEGER,
                section TEXT, text TEXT, n_chars INTEGER, chunk_seq INTEGER,
                status TEXT NOT NULL DEFAULT 'active',
                chunk_meta TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id);
            CREATE INDEX IF NOT EXISTS idx_chunks_status ON chunks(status);
            CREATE TABLE IF NOT EXISTS sync_state(
                k TEXT PRIMARY KEY, v TEXT
            );
            CREATE TABLE IF NOT EXISTS embeddings(
                chunk_id TEXT PRIMARY KEY,
                doc_id TEXT NOT NULL,
                dim INTEGER NOT NULL,
                vec BLOB NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_emb_doc ON embeddings(doc_id);
            CREATE TABLE IF NOT EXISTS index_meta(
                k TEXT PRIMARY KEY, v TEXT
            );
            """
        )
        # 旧库迁移：docs.text_damaged 覆盖层列（S8-P8e 质检门，sync 不覆盖）
        try:
            conn.execute("ALTER TABLE docs ADD COLUMN "
                         "text_damaged INTEGER NOT NULL DEFAULT 0")
        except Exception:  # noqa: BLE001 - 列已存在
            pass
        conn.commit()
    finally:
        if own:
            conn.close()


def store_mode():
    """sqlite（默认，若库已建）| files（回滚）。"""
    try:
        with open(MODE_PATH, "r", encoding="utf-8") as fp:
            m = fp.read().strip().lower()
        if m in ("files", "sqlite"):
            return m
    except OSError:
        pass
    return "sqlite" if os.path.isfile(DB_PATH) else "files"


def _jsonl_stamp():
    try:
        return "%.6f;%.6f;%d" % (
            os.path.getmtime(CATALOG_PATH), os.path.getmtime(CHUNKS_PATH),
            os.path.getsize(CHUNKS_PATH),
        )
    except OSError:
        return None


def sync_from_jsonl(verbose=False):
    """JSONL → SQLite 增量同步。已存在 doc 的 status 保留（软删不被覆盖）。"""
    ensure_schema()
    if not (os.path.isfile(CATALOG_PATH) and os.path.isfile(CHUNKS_PATH)):
        return {"ok": False, "error": "jsonl missing"}
    stamp = _jsonl_stamp()
    with _db() as conn:
        row = conn.execute("SELECT v FROM sync_state WHERE k='jsonl_stamp'").fetchone()
        if row and row["v"] == stamp:
            return {"ok": True, "skipped": True}
        with open(CATALOG_PATH, "r", encoding="utf-8") as fp:
            catalog = json.load(fp)
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        n_docs = 0
        for d in catalog.get("docs", []):
            meta = json.dumps(d, ensure_ascii=False, separators=(",", ":"))
            conn.execute(
                "INSERT INTO docs(doc_id,guideline,sha256,n_pages,n_chunks,file,source,"
                "created_at,updated_at,doc_meta) VALUES(?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(doc_id) DO UPDATE SET guideline=excluded.guideline,"
                "sha256=excluded.sha256, n_pages=excluded.n_pages, n_chunks=excluded.n_chunks,"
                "file=excluded.file, updated_at=excluded.updated_at, doc_meta=excluded.doc_meta",
                (d.get("doc_id"), d.get("guideline"), d.get("sha256"), d.get("n_pages"),
                 d.get("n_chunks"), d.get("file"), d.get("source", "baseline"), now, now, meta),
            )
            n_docs += 1
        n_chunks = 0
        with open(CHUNKS_PATH, "r", encoding="utf-8") as fp:
            for line in fp:
                line = line.strip()
                if not line:
                    continue
                c = json.loads(line)
                meta = json.dumps(c, ensure_ascii=False, separators=(",", ":"))
                conn.execute(
                    "INSERT INTO chunks(chunk_id,doc_id,guideline,pdf,pdf_page,pdf_page_end,"
                    "section,text,n_chars,chunk_seq,chunk_meta) VALUES(?,?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(chunk_id) DO UPDATE SET guideline=excluded.guideline,"
                    "pdf=excluded.pdf, pdf_page=excluded.pdf_page, pdf_page_end=excluded.pdf_page_end,"
                    "section=excluded.section, text=excluded.text, n_chars=excluded.n_chars,"
                    "chunk_meta=excluded.chunk_meta",
                    (c.get("chunk_id"), c.get("doc_id"), c.get("guideline"), c.get("pdf"),
                     c.get("pdf_page"), c.get("pdf_page_end"), c.get("section", ""),
                     c.get("text", ""), c.get("n_chars"), c.get("chunk_seq"), meta),
                )
                n_chunks += 1
        conn.execute(
            "INSERT INTO sync_state(k,v) VALUES('jsonl_stamp',?) "
            "ON CONFLICT(k) DO UPDATE SET v=excluded.v", (stamp,)
        )
        conn.commit()
    if verbose:
        print("synced docs=%d chunks=%d" % (n_docs, n_chunks))
    return {"ok": True, "n_docs": n_docs, "n_chunks": n_chunks}


def load_catalog_and_chunks(include_deleted=False):
    """还原旧 _lib_cache 同构数据（catalog dict / chunks list / by_doc）。"""
    ensure_schema()
    # JSONL 可能刚被 ingest 更新 → 先同步再读
    sync_from_jsonl()
    with _db() as conn:
        dwhere = "" if include_deleted else " WHERE status='active'"
        cwhere = "" if include_deleted else " WHERE status='active'"
        drows = conn.execute("SELECT doc_meta, status, text_damaged FROM docs"
                             + dwhere + " ORDER BY rowid").fetchall()
        crows = conn.execute(
            "SELECT chunk_meta FROM chunks" + cwhere + " ORDER BY rowid"
        ).fetchall()
        n_docs = conn.execute(
            "SELECT COUNT(*) n FROM docs WHERE status='active'").fetchone()["n"]
        n_chunks = conn.execute(
            "SELECT COUNT(*) n FROM chunks WHERE status='active'").fetchone()["n"]
    docs = []
    for r in drows:
        d = json.loads(r["doc_meta"])
        d["status"] = r["status"]  # 合并软删状态供回收站 UI 使用
        d["text_damaged"] = int(r["text_damaged"] or 0)  # 质检门标记（S8-P8e）
        docs.append(d)
    chunks = [json.loads(r["chunk_meta"]) for r in crows]
    by_doc = {}
    for c in chunks:
        by_doc.setdefault(c.get("doc_id"), []).append(c)
    built_at = None
    try:
        with open(CATALOG_PATH, "r", encoding="utf-8") as fp:
            built_at = json.load(fp).get("built_at")
    except OSError:
        pass
    catalog = {"n_docs": n_docs, "n_chunks": n_chunks, "built_at": built_at, "docs": docs}
    return catalog, chunks, by_doc


def set_text_damaged(doc_id, flag):
    """质检门标记（S8-P8e）：text_damaged 覆盖层列，sync 不覆盖（同 status 策略）。

    语义：文本层损坏（不可清洗乱码）→ 1，QA 检索排除、浏览保留并显示标识。
    """
    ensure_schema()
    sync_from_jsonl()
    with _db() as conn:
        conn.execute(
            "UPDATE docs SET text_damaged=?, updated_at=? WHERE doc_id=?",
            (1 if flag else 0, time.strftime("%Y-%m-%d %H:%M:%S"), doc_id))
        conn.commit()
    return {"ok": True, "doc_id": doc_id, "text_damaged": 1 if flag else 0}


def soft_delete_doc(doc_id):
    """软删：浏览/检索立即过滤；JSONL 不动（可回滚）。"""
    ensure_schema()
    with _db() as conn:
        cur = conn.execute(
            "UPDATE docs SET status='deleted', updated_at=? WHERE doc_id=? AND status='active'",
            (time.strftime("%Y-%m-%d %H:%M:%S"), doc_id),
        )
        conn.execute(
            "UPDATE chunks SET status='deleted' WHERE doc_id=?", (doc_id,))
        conn.commit()
    return cur.rowcount > 0


def restore_doc(doc_id):
    """恢复软删文档：deleted → active，浏览/检索立即可见。"""
    ensure_schema()
    with _db() as conn:
        cur = conn.execute(
            "UPDATE docs SET status='active', updated_at=? WHERE doc_id=? AND status='deleted'",
            (time.strftime("%Y-%m-%d %H:%M:%S"), doc_id),
        )
        conn.execute(
            "UPDATE chunks SET status='active' WHERE doc_id=? AND status='deleted'",
            (doc_id,))
        conn.commit()
    return cur.rowcount > 0


def hard_delete_doc(doc_id):
    """硬删（admin 压缩用）：删行 + 返回 PDF 相对路径由调用方删文件。"""
    ensure_schema()
    with _db() as conn:
        row = conn.execute("SELECT file FROM docs WHERE doc_id=?", (doc_id,)).fetchone()
        conn.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
        conn.execute("DELETE FROM docs WHERE doc_id=?", (doc_id,))
        conn.execute("DELETE FROM embeddings WHERE doc_id=?", (doc_id,))
        conn.commit()
    _cache["stamp"] = None  # 强制下次重载
    return None if row is None else row["file"]


def deleted_doc_ids():
    """软删 doc_id 集合（P2：检索侧过滤，删除立即生效）。fail-safe 返回空集。"""
    try:
        ensure_schema()
        with _db() as conn:
            rows = conn.execute(
                "SELECT doc_id FROM docs WHERE status='deleted'").fetchall()
        return {r["doc_id"] for r in rows}
    except Exception:  # noqa: BLE001 —— 检索路绝不因库层故障中断
        return set()


def upsert_embeddings(rows):
    """rows: [(chunk_id, doc_id, dim, vec_bytes)]，向量 float32 原始字节。"""
    ensure_schema()
    with _db() as conn:
        conn.executemany(
            "INSERT INTO embeddings(chunk_id,doc_id,dim,vec) VALUES(?,?,?,?) "
            "ON CONFLICT(chunk_id) DO UPDATE SET doc_id=excluded.doc_id,"
            "dim=excluded.dim, vec=excluded.vec", rows)
        conn.commit()


def get_embeddings(chunk_ids=None):
    """{chunk_id: bytes}；chunk_ids=None 取全量。"""
    ensure_schema()
    with _db() as conn:
        if chunk_ids is None:
            rows = conn.execute("SELECT chunk_id,vec FROM embeddings").fetchall()
        else:
            rows = []
            for i in range(0, len(chunk_ids), 500):
                part = list(chunk_ids)[i:i + 500]
                q = ",".join("?" * len(part))
                rows.extend(conn.execute(
                    "SELECT chunk_id,vec FROM embeddings WHERE chunk_id IN (%s)" % q,
                    part).fetchall())
    return {r["chunk_id"]: r["vec"] for r in rows}


def set_index_meta(k, v):
    ensure_schema()
    with _db() as conn:
        conn.execute(
            "INSERT INTO index_meta(k,v) VALUES(?,?) "
            "ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))
        conn.commit()


def get_index_meta():
    ensure_schema()
    with _db() as conn:
        rows = conn.execute("SELECT k,v FROM index_meta").fetchall()
    return {r["k"]: r["v"] for r in rows}


def purge_doc_from_jsonl(doc_id):
    """硬删时同步从 JSONL 移除该文档（fcntl 锁 + 原子替换，与 ingest 同模式）。
    只删目标 doc 的行；GL 前缀行永不触碰（除非目标本身就是）。"""
    import fcntl
    if not (os.path.isfile(CATALOG_PATH) and os.path.isfile(CHUNKS_PATH)):
        return False
    lock_path = os.path.join(LIB_DIR, ".ingest.lock")
    with open(lock_path, "a+") as lockfp:
        fcntl.flock(lockfp, fcntl.LOCK_EX)
        try:
            with open(CATALOG_PATH, "r", encoding="utf-8") as fp:
                cat = json.load(fp)
            docs = [d for d in cat.get("docs", []) if d.get("doc_id") != doc_id]
            if len(docs) == len(cat.get("docs", [])):
                return False  # 本来就不在 JSONL
            cat["docs"] = docs
            cat["n_docs"] = len(docs)
            n_chunks = 0
            kept = []
            with open(CHUNKS_PATH, "r", encoding="utf-8") as fp:
                for line in fp:
                    s = line.strip()
                    if not s:
                        continue
                    c = json.loads(s)
                    if c.get("doc_id") == doc_id:
                        continue
                    kept.append(line if line.endswith("\n") else line + "\n")
                    n_chunks += 1
            cat["n_chunks"] = n_chunks
            _atomic_write(CATALOG_PATH, json.dumps(cat, ensure_ascii=False, indent=1))
            _atomic_write(CHUNKS_PATH, "".join(kept))
            return True
        finally:
            fcntl.flock(lockfp, fcntl.LOCK_UN)


def _atomic_write(path, text):
    staging = os.path.join(os.path.dirname(path), "." + os.path.basename(path) + ".staging")
    with open(staging, "w", encoding="utf-8") as fp:
        fp.write(text)
        fp.flush()
        os.fsync(fp.fileno())
    os.replace(staging, path)


def export_jsonl(out_dir):
    """DB → JSONL 导出（备份 / S7c 兼容）。含被软删文档（全量）。"""
    catalog, chunks, _ = load_catalog_and_chunks(include_deleted=True)
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "catalog.json"), "w", encoding="utf-8") as fp:
        json.dump(catalog, fp, ensure_ascii=False, indent=1)
    with open(os.path.join(out_dir, "chunks.jsonl"), "w", encoding="utf-8") as fp:
        for c in chunks:
            fp.write(json.dumps(c, ensure_ascii=False) + "\n")
    return os.path.join(out_dir, "catalog.json"), os.path.join(out_dir, "chunks.jsonl")
