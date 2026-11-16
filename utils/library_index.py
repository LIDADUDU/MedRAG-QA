"""P2 索引联动（S8）：data/docs_gl_ext/ 并行增量索引 + embeddings 入库。

定位（见 data/eval/system_auth_db_design.md §4、s7c_extension_design.md §3-4）：
  * 只写 data/docs_gl_ext/，data/docs_gl/ 五文件永不触碰（976 基准字节稳定）；
  * 只收 LB 命名空间段（chunk_id 前缀 LB），排序键 (doc_id, pdf_page, chunk_id)
    ——LB 段自带稳定 id，不走 build_guideline_index 的 DOCS.index() 重编号；
  * 向量同步入库 library.db embeddings 表：增量 add 之后全量重建免重编码；
  * 软删/硬删都不改索引文件：检索侧按 docs.status='active' 过滤（删除立即生效），
    硬删遗留向量由 admin 手动重建清除（IndexFlatIP 不支持删除单条）。

fail-safe：本模块任何故障只影响 ext 能力，绝不影响 GL 既有检索与 /qa。
"""
from __future__ import annotations

import datetime
import json
import os
import re
import threading

import faiss
import numpy as np

from . import library_db as libdb

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
EXT_DIR = os.path.join(BASE_DIR, "data", "docs_gl_ext")
GL_DIR = os.path.join(BASE_DIR, "data", "docs_gl")
LIB_CHUNKS = os.path.join(BASE_DIR, "data", "library", "chunks.jsonl")
LOCK_PATH = os.path.join(EXT_DIR, ".index.lock")

_FILES = ("doc_faiss.index", "chunk_ids.npy", "chunks.jsonl", "BUILD_META.json")
_lock = threading.Lock()

RE_LB = re.compile(r"^LB")


def _paths():
    return {name: os.path.join(EXT_DIR, name) for name in _FILES}


def _write_atomic(path, text):
    staging = os.path.join(os.path.dirname(path), "." + os.path.basename(path) + ".staging")
    with open(staging, "w", encoding="utf-8", newline="\n") as fp:
        fp.write(text)
        fp.flush()
        os.fsync(fp.fileno())
    os.replace(staging, path)


def _write_index_atomic(index, path):
    staging = path + ".staging"
    faiss.write_index(index, staging)
    os.replace(staging, path)


def _write_ids_atomic(ids, path):
    # np.save 对非 .npy 结尾的路径会补后缀 → staging 必须以 .npy 结尾
    staging = os.path.join(os.path.dirname(path), "." + os.path.basename(path) + ".staging.npy")
    np.save(staging, np.asarray(ids))
    os.replace(staging, path)


def index_auto_refresh():
    """上传后是否自动增量更新 ext 索引（DEFAULTS←YAML←settings 三层覆盖）。

    bug 修复（2026-11-16）：原先只读 routing_config（YAML），绕过 admin 设置表
    覆盖层导致面板开关不生效；现改读 doc_retrieval.effective_settings()。
    """
    try:
        from .doc_retrieval import effective_settings
        return bool(effective_settings().get("index_auto_refresh", True))
    except Exception:  # noqa: BLE001
        return True


def gl_chunk_ids():
    """GL 基准 chunk_id 集合（只读 data/docs_gl/chunk_ids.npy，仅用于断言）。"""
    return {str(x) for x in np.load(os.path.join(GL_DIR, "chunk_ids.npy"))}


def lb_rows():
    """library chunks.jsonl 中的 LB 行，按 (doc_id, pdf_page, chunk_id) 稳定排序。"""
    rows = []
    with open(LIB_CHUNKS, "r", encoding="utf-8") as fp:
        for line in fp:
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            cid = str(rec.get("chunk_id") or "")
            if RE_LB.match(cid):
                rows.append(rec)
    rows.sort(key=lambda r: (r.get("doc_id") or "", r.get("pdf_page") or 0,
                             r.get("chunk_id") or ""))
    return rows


def _encode(rows, progress=None):
    """与 build_guideline_index.embed_chunks 同语义：逐条 encode_text + L2 归一。"""
    from .Embedding import LoadModel, encode_text
    model, tokenizer = LoadModel()
    vecs = []
    for i, r in enumerate(rows):
        vecs.append(encode_text(model, tokenizer, r.get("text") or "")[0])
        if progress and (i + 1) % 500 == 0:
            progress("encoded %d/%d" % (i + 1, len(rows)))
    arr = np.asarray(vecs, dtype=np.float32)
    faiss.normalize_L2(arr)
    return arr


def add_doc(doc_id, chunks=None):
    """上传自动增量：编码新 doc 的 LB 段 → embeddings 入库 → ext 索引追加。

    chunks=None 时从 chunks.jsonl 回读该 doc 的行。幂等：已入索引的 chunk 跳过。
    """
    with _lock:
        import fcntl
        os.makedirs(EXT_DIR, exist_ok=True)
        lockfp = open(LOCK_PATH, "a+")
        fcntl.flock(lockfp, fcntl.LOCK_EX)
        try:
            if chunks is None:
                chunks = [r for r in lb_rows() if r.get("doc_id") == doc_id]
            chunks = [r for r in chunks if RE_LB.match(str(r.get("chunk_id") or ""))]
            if not chunks:
                return {"ok": True, "n_added": 0, "skipped": True, "reason": "no LB chunks"}
            chunks.sort(key=lambda r: (r.get("doc_id") or "", r.get("pdf_page") or 0,
                                       r.get("chunk_id") or ""))
            p = _paths()
            old_ids = []
            if os.path.isfile(p["chunk_ids.npy"]):
                old_ids = [str(x) for x in np.load(p["chunk_ids.npy"])]
            known = set(old_ids)
            new = [r for r in chunks if r["chunk_id"] not in known]
            if not new:
                return {"ok": True, "n_added": 0, "skipped": True, "reason": "already indexed"}
            arr = _encode(new)
            libdb.upsert_embeddings([
                (r["chunk_id"], r.get("doc_id") or "", int(arr.shape[1]),
                 arr[i].tobytes())
                for i, r in enumerate(new)
            ])
            if os.path.isfile(p["doc_faiss.index"]):
                index = faiss.read_index(p["doc_faiss.index"])
            else:
                index = faiss.IndexFlatIP(arr.shape[1])
            index.add(arr)
            all_ids = old_ids + [r["chunk_id"] for r in new]
            _write_index_atomic(index, p["doc_faiss.index"])
            _write_ids_atomic(all_ids, p["chunk_ids.npy"])
            with open(p["chunks.jsonl"], "a", encoding="utf-8", newline="\n") as fp:
                for r in new:
                    fp.write(json.dumps(r, ensure_ascii=False) + "\n")
            libdb.set_index_meta("last_add_at", datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
            libdb.set_index_meta("last_add_doc", doc_id)
            libdb.set_index_meta("n_vectors", index.ntotal)
            return {"ok": True, "n_added": len(new), "ntotal": int(index.ntotal)}
        finally:
            fcntl.flock(lockfp, fcntl.LOCK_UN)
            lockfp.close()


def rebuild(progress=None):
    """全量构建/重建 data/docs_gl_ext/（向量优先取库，缺失补编码）。

    断言（s7c 铁律）：ext ∩ GL = ∅、ext 不含 GL 前缀行、两次构建排序稳定。
    """
    rows = lb_rows()
    if not rows:
        return {"ok": False,
                "error": "no LB rows in data/library/chunks.jsonl; nothing to rebuild"}
    gl_ids = gl_chunk_ids()
    ext_ids = [r["chunk_id"] for r in rows]
    assert not (set(ext_ids) & gl_ids), "ext/GL chunk_id collision"
    assert all(RE_LB.match(c) for c in ext_ids), "non-LB row leaked into ext"
    assert len(ext_ids) == len(set(ext_ids)), "duplicate ext chunk_id"
    if progress:
        progress("LB rows: %d (GL baseline %d, disjoint OK)" % (len(rows), len(gl_ids)))

    emb = libdb.get_embeddings()
    missing = [r for r in rows if r["chunk_id"] not in emb]
    if missing:
        if progress:
            progress("encoding %d missing vectors..." % len(missing))
        arr_new = _encode(missing, progress=progress)
        libdb.upsert_embeddings([
            (r["chunk_id"], r.get("doc_id") or "", int(arr_new.shape[1]),
             arr_new[i].tobytes())
            for i, r in enumerate(missing)
        ])
        emb.update({r["chunk_id"]: arr_new[i].tobytes()
                    for i, r in enumerate(missing)})

    dim = len(next(iter(emb.values()))) // 4
    arr = np.asarray([np.frombuffer(emb[r["chunk_id"]], dtype=np.float32)
                      for r in rows], dtype=np.float32)
    assert arr.shape == (len(rows), dim), "vector table shape mismatch"
    index = faiss.IndexFlatIP(dim)
    index.add(arr)

    os.makedirs(EXT_DIR, exist_ok=True)
    p = _paths()
    with _lock:
        import fcntl
        lockfp = open(LOCK_PATH, "a+")
        fcntl.flock(lockfp, fcntl.LOCK_EX)
        try:
            _write_index_atomic(index, p["doc_faiss.index"])
            _write_ids_atomic(ext_ids, p["chunk_ids.npy"])
            _write_atomic(p["chunks.jsonl"],
                          "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
            sha_list = []
            try:
                with open(os.path.join(BASE_DIR, "data", "library", "catalog.json"),
                          "r", encoding="utf-8") as fp:
                    for d in json.load(fp).get("docs", []):
                        if d.get("source") in ("uploaded", "library-upload"):
                            sha_list.append(d.get("sha256"))
            except OSError:
                pass
            meta = {
                "built_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "n_chunks": len(rows),
                "dim": int(dim),
                "index": "IndexFlatIP (L2-normalized, cosine)",
                "encoder": "utils/Embedding.LoadModel + encode_text (bge-large-zh-v1.5)",
                "namespace": "LB only (chunk_id ^LB), sorted by (doc_id, pdf_page, chunk_id)",
                "source": "data/library/chunks.jsonl (LB rows)",
                "n_uploaded_docs": len(sha_list),
                "uploaded_sha256": sha_list,
            }
            _write_atomic(p["BUILD_META.json"], json.dumps(meta, ensure_ascii=False, indent=2))
            libdb.set_index_meta("built_at", meta["built_at"])
            libdb.set_index_meta("n_vectors", len(rows))
            libdb.set_index_meta("dim", dim)
        finally:
            fcntl.flock(lockfp, fcntl.LOCK_UN)
            lockfp.close()
    if progress:
        progress("ext index written: ntotal=%d dim=%d" % (index.ntotal, dim))
    return {"ok": True, "n_chunks": len(rows), "dim": int(dim), "ntotal": int(index.ntotal)}


def status():
    """索引状态（不加载 faiss，只读 npy/meta/库表计数）。"""
    p = _paths()
    out = {"ext_dir": EXT_DIR, "exists": os.path.isdir(EXT_DIR)}
    try:
        if os.path.isfile(p["chunk_ids.npy"]):
            out["n_vectors"] = int(len(np.load(p["chunk_ids.npy"])))
        else:
            out["n_vectors"] = 0
        if os.path.isfile(p["BUILD_META.json"]):
            with open(p["BUILD_META.json"], "r", encoding="utf-8") as fp:
                meta = json.load(fp)
            out["built_at"] = meta.get("built_at")
            out["dim"] = meta.get("dim")
            out["n_uploaded_docs"] = meta.get("n_uploaded_docs")
        out["index_meta"] = libdb.get_index_meta()
        out["n_embeddings"] = len(libdb.get_embeddings())
        with libdb._db() as conn:
            out["n_docs_active"] = conn.execute(
                "SELECT COUNT(*) n FROM docs WHERE status='active'").fetchone()["n"]
            out["n_docs_deleted"] = conn.execute(
                "SELECT COUNT(*) n FROM docs WHERE status='deleted'").fetchone()["n"]
    except Exception as e:  # noqa: BLE001
        out["error"] = "%s: %s" % (type(e).__name__, e)
    return out
