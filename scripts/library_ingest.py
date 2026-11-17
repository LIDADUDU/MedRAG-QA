#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""S7b: ingest ONE uploaded PDF into the INDEPENDENT browse library.

Hard constraints (see 11.15 design review / S7a commit 43f7ea0):
  * never writes data/docs_gl/, never touches the QA chain;
    (P2 2026-11-16: may append to data/docs_gl_ext/ only -- the parallel LB
    index -- via utils.library_index.add_doc, gated by index_auto_refresh;
    the 976-chunk docs_gl baseline and QA FAISS stay byte-identical)
  * reuses build_guideline_index.flow_to_chunks VERBATIM -- DOCS is extended
    only inside this short-lived subprocess, so the chunking rules are exactly
    the same and the 976 baseline chunk_ids (GL01..GL06) are never renumbered;
  * new chunk_ids live in an sha256-derived "LB..." namespace, so two uploads
    can never collide with each other or with the citation benchmark;
  * catalog.json / chunks.jsonl are replaced atomically under an fcntl lock;
  * page assertion runs BEFORE S5d text cleanup, same order as the original
    builder, and any failure aborts the ingest (no partial library state).

Job protocol: writes data/library/jobs/<job_id>.json with
  status: queued | running | succeeded | failed | duplicate
  stage : validate | chunking | page_assert | merge | index_add | done | failed
"""

import argparse
import datetime
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import shutil
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from utils.text_sanitize import assess_texts, strip_garble  # noqa: E402 乱码治理（S8-P8e）

LIB_DIR = os.path.join(ROOT, "data", "library")
JOBS_DIR = os.path.join(LIB_DIR, "jobs")
PDFS_DIR = os.path.join(LIB_DIR, "pdfs")
CATALOG = os.path.join(LIB_DIR, "catalog.json")
CHUNKS = os.path.join(LIB_DIR, "chunks.jsonl")
LOCK = os.path.join(LIB_DIR, ".ingest.lock")

RE_JOB = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MAX_BYTES = 80 * 1024 * 1024


def now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def write_json_atomic(path, obj):
    staging = os.path.join(os.path.dirname(path), "." + os.path.basename(path) + ".staging")
    with open(staging, "w", encoding="utf-8") as fp:
        json.dump(obj, fp, ensure_ascii=False, indent=2)
        fp.flush()
        os.fsync(fp.fileno())
    os.replace(staging, path)


def write_chunks_atomic(path, rows):
    staging = os.path.join(os.path.dirname(path), "." + os.path.basename(path) + ".staging")
    with open(staging, "w", encoding="utf-8", newline="\n") as fp:
        for c in rows:
            fp.write(json.dumps(c, ensure_ascii=False) + "\n")
        fp.flush()
        os.fsync(fp.fileno())
    os.replace(staging, path)


def set_job(job_id, **kw):
    p = os.path.join(JOBS_DIR, job_id + ".json")
    data = {}
    if os.path.isfile(p):
        try:
            with open(p, "r", encoding="utf-8") as fp:
                data = json.load(fp)
        except Exception:  # noqa: BLE001 - a broken job file must not kill ingest
            pass
    data.update(kw)
    data["job_id"] = job_id
    data["updated_at"] = now()
    write_json_atomic(p, data)


def load_bgi():
    """Import the baseline builder WITHOUT running its main().

    The builder reads sys.argv[1] as OUT_DIR at import time, so argv is isolated.
    """
    saved = sys.argv
    try:
        sys.argv = [saved[0]]
        spec = importlib.util.spec_from_file_location(
            "_bgi_for_library", os.path.join(ROOT, "scripts", "build_guideline_index.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.argv = saved


def build_flow_from_path(bgi, path):
    """build_guideline_index.build_flow with a parameterised path (same logic).

    S8-P8e 乱码治理：块文本先剔除 PUA/异体字游程再进 flow（页面文本同口径，
    页码断言两侧一致）；损伤评估在剔除**之前**做（剔除会销毁信号），
    质量结果随 5 元组返回供质检门用。GL 基准（data/docs_gl/）不经此路径。
    """
    pdf = bgi.pymupdf.open(path)
    flow, page_texts, figure_pages, raw_segs = [], {}, [], []
    n_pages = pdf.page_count
    for pno in range(n_pages):
        page = pdf[pno]
        blocks, printed, n_img, n_chars = bgi.extract_page(page)
        pdf_page = pno + 1
        if n_img >= 1 and n_chars < 120:
            figure_pages.append(pdf_page)
            continue
        raw_segs.extend(b["text"] for b in blocks)          # ③ 评估用原始文本
        cleaned = [strip_garble(b["text"]) for b in blocks]  # ② 乱码剔除
        page_texts[pdf_page] = "\n".join(cleaned)
        for b, t in zip(blocks, cleaned):
            if not t.strip():
                continue
            flow.append((t, pdf_page, bgi.is_heading(t)))
    pdf.close()
    quality = assess_texts(raw_segs)
    return flow, page_texts, figure_pages, n_pages, quality


def summarize_doc(meta, chunks):
    """Same per-doc shape as build_library_catalog.build()."""
    pages, sections = {}, {}
    for c in chunks:
        p = c.get("pdf_page")
        pages[p] = pages.get(p, 0) + 1
        sec = (c.get("section") or "").strip()
        if sec:
            rec = sections.setdefault(sec, {"section": sec, "n_chunks": 0,
                                            "first_page": p,
                                            "sample_chunk_id": c.get("chunk_id")})
            rec["n_chunks"] += 1
    return {
        "doc_id": meta["doc_id"],
        "guideline": meta["guideline"],
        "file": meta["file"],
        "sha256": meta["sha256"],
        "n_pages": meta["n_pages"],
        "n_chunks": len(chunks),
        "figure_pages": meta.get("figure_pages", []),
        "pages": [{"page": p, "n_chunks": pages[p]} for p in sorted(pages)],
        "sections": sorted(sections.values(), key=lambda x: (x["first_page"], x["section"])),
        "pdf_base": "/qa/library/pdfs/",
        "source": "uploaded",
        "uploaded_at": now(),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--job", required=True)
    ap.add_argument("--file", required=True, help="temp upload path (relative to project root)")
    ap.add_argument("--name", default="", help="display name of the guideline")
    args = ap.parse_args()

    job_id = args.job
    if not RE_JOB.match(job_id):
        raise SystemExit("invalid job id")
    os.makedirs(JOBS_DIR, exist_ok=True)
    os.makedirs(PDFS_DIR, exist_ok=True)

    src = args.file if os.path.isabs(args.file) else os.path.join(ROOT, args.file)
    set_job(job_id, status="running", stage="validate", started_at=now())

    try:
        if not os.path.isfile(src):
            raise RuntimeError("upload temp file missing")
        if os.path.getsize(src) > MAX_BYTES:
            raise RuntimeError("file exceeds 80 MB limit")
        with open(src, "rb") as fp:
            if fp.read(5) != b"%PDF-":
                raise RuntimeError("not a PDF (magic bytes mismatch)")
            fp.seek(0)
            sha = hashlib.sha256(fp.read()).hexdigest()

        name = (args.name or "").strip()[:120] or ("上传指南-" + sha[:8])
        doc_id = "LB" + sha[:10].upper()
        pdf_name = doc_id + ".pdf"
        prefix = "LB" + sha[:8].upper()

        bgi = load_bgi()
        set_job(job_id, stage="chunking", sha256=sha)
        flow, page_texts, figure_pages, n_pages, quality = build_flow_from_path(bgi, src)
        if not flow:
            raise RuntimeError("no extractable text layer (scanned PDF needs OCR)")

        doc = {"file": pdf_name, "doc_id": doc_id, "guideline": name}
        # Reuse the original chunker verbatim: DOCS is appended only in this
        # throw-away subprocess, so GL01..GL06 numbering is never changed.
        bgi.DOCS.append(doc)
        try:
            chunks = bgi.flow_to_chunks(doc, flow, page_texts)
        finally:
            bgi.DOCS.pop()
        if not chunks:
            raise RuntimeError("no chunks produced (text too short to segment)")

        for c in chunks:
            c["chunk_id"] = re.sub(r"^GL\d+", prefix, c["chunk_id"])
            c["doc_id"] = doc_id
            c["guideline"] = name
            c["pdf"] = pdf_name
            c["source"] = "library-upload"
            c["pdf_base"] = "/qa/library/pdfs/"

        set_job(job_id, stage="page_assert")
        stats = bgi.validate_pages(chunks, {doc_id: page_texts})
        if stats["assert_fail"]:
            raise RuntimeError("page assertion failed %d/%d chunks"
                               % (stats["assert_fail"], stats["assert_ok"] + stats["assert_fail"]))
        bgi.clean_chunks(chunks)  # S5d cleanup AFTER assertion, ids stay stable

        set_job(job_id, stage="merge")
        lockfp = open(LOCK, "a+")
        fcntl.flock(lockfp, fcntl.LOCK_EX)
        try:
            with open(CATALOG, "r", encoding="utf-8") as fp:
                cat = json.load(fp)
            rows = []
            with open(CHUNKS, "r", encoding="utf-8") as fp:
                for line in fp:
                    if line.strip():
                        rows.append(json.loads(line))

            dup = next((d for d in cat.get("docs", [])
                        if d.get("sha256") == sha or d.get("doc_id") == doc_id), None)
            if dup:
                set_job(job_id, status="duplicate", stage="done", doc_id=dup["doc_id"],
                        message="identical PDF already in library",
                        finished_at=now())
                return

            meta = {"doc_id": doc_id, "guideline": name, "file": pdf_name,
                    "sha256": sha, "n_pages": n_pages, "n_chunks": len(chunks),
                    "figure_pages": figure_pages}
            cat["docs"].append(summarize_doc(meta, chunks))
            cat["n_docs"] = len(cat["docs"])
            cat["n_chunks"] = len(rows) + len(chunks)
            cat["built_at"] = now()

            # PDF first, so a freshly published catalog never points at a missing file.
            dst = os.path.join(PDFS_DIR, pdf_name)
            stg = os.path.join(PDFS_DIR, "." + pdf_name + ".staging")
            shutil.copyfile(src, stg)
            os.replace(stg, dst)
            write_chunks_atomic(CHUNKS, rows + chunks)
            write_json_atomic(CATALOG, cat)
        finally:
            fcntl.flock(lockfp, fcntl.LOCK_UN)
            lockfp.close()

        # P2 索引联动：上传成功后自动增量 add（index_auto_refresh=false 时跳过）。
        # 任何失败只记录进 job，不影响 ingest 成功状态（fail-safe）。
        set_job(job_id, stage="index_add")
        idx_info = {"attempted": False}
        # S8-P8e 质检门：文本层损坏 → 落库标记（sync 覆盖层）+ 跳过检索索引
        # （浏览保留并显示标识，QA 检索由 _live_doc_ids 排除）。标记失败不阻断。
        try:
            from utils import library_db as libdb
            libdb.set_text_damaged(doc_id, quality.get("text_damaged", 0))
        except Exception as e:  # noqa: BLE001
            idx_info["mark_error"] = "%s: %s" % (type(e).__name__, e)
        if quality.get("text_damaged"):
            idx_info = {"attempted": False, "skipped": "text_damaged"}
        else:
            try:
                from utils import library_index as lidx
                if lidx.index_auto_refresh():
                    idx_info = {"attempted": True,
                                "result": lidx.add_doc(doc_id, chunks=chunks)}
            except Exception as e:  # noqa: BLE001 - index add must never fail ingest
                idx_info = {"attempted": True,
                            "error": "%s: %s" % (type(e).__name__, e)}

        set_job(job_id, status="succeeded", stage="done", doc_id=doc_id,
                guideline=name, n_pages=n_pages, n_chunks=len(chunks),
                page_assert=stats, sha256=sha, finished_at=now(),
                index_add=idx_info, text_quality=quality,
                message=("text layer damaged: marked and excluded from QA retrieval"
                         if quality.get("text_damaged")
                         else "browse index updated; QA FAISS untouched"))
        print("INGEST_OK %s %s chunks=%d" % (job_id, doc_id, len(chunks)), flush=True)
    except Exception as e:  # noqa: BLE001 - report every failure through the job file
        set_job(job_id, status="failed", stage="failed",
                error="%s: %s" % (type(e).__name__, e), finished_at=now())
        raise
    finally:
        try:
            if os.path.isfile(src) and os.path.basename(os.path.dirname(src)) == "uploads":
                os.remove(src)
        except OSError:
            pass


if __name__ == "__main__":
    main()
