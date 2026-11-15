#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the independent guideline library catalog (browse layer).

Read-only over data/docs_gl/: never writes back to the QA index, never rebuilds
FAISS, never changes chunk_id.  The library lives in data/library/ on purpose —
it is a separate browse index, so adding guidelines here cannot affect the
120-question citation benchmark or any ablation baseline.

Re-run after new guidelines are ingested (phase 2 upload pipeline).
"""

import datetime
import json
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
SRC_DIR = os.path.join(ROOT, "data", "docs_gl")
OUT_DIR = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "data", "library")


def load_jsonl(path):
    rows = []
    with open(path, "r", encoding="utf-8") as fp:
        for line in fp:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def build():
    src_chunks = os.path.join(SRC_DIR, "chunks.jsonl")
    src_meta = os.path.join(SRC_DIR, "docs_meta.json")
    for p in (src_chunks, src_meta):
        if not os.path.isfile(p):
            raise SystemExit("source index missing: %s" % p)

    chunks = load_jsonl(src_chunks)
    with open(src_meta, "r", encoding="utf-8") as fp:
        metas = json.load(fp)

    by_doc = {}
    for c in chunks:
        by_doc.setdefault(c.get("doc_id"), []).append(c)

    docs = []
    for m in metas:
        cs = by_doc.get(m.get("doc_id"), [])
        pages = {}
        sections = {}
        for c in cs:
            p = c.get("pdf_page")
            pages[p] = pages.get(p, 0) + 1
            sec = (c.get("section") or "").strip()
            if sec:
                rec = sections.setdefault(sec, {"section": sec, "n_chunks": 0,
                                                "first_page": p, "sample_chunk_id": c.get("chunk_id")})
                rec["n_chunks"] += 1
        docs.append({
            "doc_id": m.get("doc_id"),
            "guideline": m.get("guideline"),
            "file": m.get("file"),
            "sha256": m.get("sha256"),
            "n_pages": m.get("n_pages"),
            "n_chunks": len(cs),
            "figure_pages": m.get("figure_pages", []),
            "pages": [{"page": p, "n_chunks": pages[p]} for p in sorted(pages)],
            "sections": sorted(sections.values(), key=lambda x: (x["first_page"], x["section"])),
        })

    catalog = {
        "schema": "library-catalog-v1",
        "built_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": "data/docs_gl/{chunks.jsonl,docs_meta.json} (read-only snapshot)",
        "n_docs": len(docs),
        "n_chunks": len(chunks),
        "note": "Browse layer only. Not connected to QA retrieval (data/docs_gl FAISS).",
        "docs": docs,
    }

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(os.path.join(OUT_DIR, "catalog.json"), "w", encoding="utf-8") as fp:
        json.dump(catalog, fp, ensure_ascii=False, indent=2)
    with open(os.path.join(OUT_DIR, "chunks.jsonl"), "w", encoding="utf-8") as fp:
        for c in chunks:
            fp.write(json.dumps(c, ensure_ascii=False) + "\n")

    print("library built: %d docs / %d chunks -> %s" % (len(docs), len(chunks), OUT_DIR), flush=True)
    for d in docs:
        print("  %s: pages=%d chunks=%d page_groups=%d sections=%d"
              % (d["doc_id"], d["n_pages"], d["n_chunks"], len(d["pages"]), len(d["sections"])), flush=True)


if __name__ == "__main__":
    build()
