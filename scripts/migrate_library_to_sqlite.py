#!/usr/bin/env python3
"""P1 迁移：catalog.json + chunks.jsonl → SQLite 投影，逐行对账。

用法（cwd = 仓库根）：
  python3 scripts/migrate_library_to_sqlite.py            # 迁移 + 对账
  python3 scripts/migrate_library_to_sqlite.py --verify-only
  python3 scripts/migrate_library_to_sqlite.py --export /tmp/out
不修改 JSONL；幂等可重跑。
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from utils import library_db as L  # noqa: E402
from utils import auth as A  # noqa: E402


def verify():
    ok = True
    with L._db() as conn:
        n_docs = conn.execute("SELECT COUNT(*) n FROM docs").fetchone()["n"]
        n_chunks = conn.execute("SELECT COUNT(*) n FROM chunks").fetchone()["n"]
        sha_rows = conn.execute("SELECT doc_id, sha256 FROM docs").fetchall()
        cid_rows = conn.execute("SELECT chunk_id, text FROM chunks").fetchall()

    with open(L.CATALOG_PATH, "r", encoding="utf-8") as fp:
        cat = json.load(fp)
    src_docs = {d["doc_id"]: d.get("sha256") for d in cat.get("docs", [])}
    src_cids = {}
    with open(L.CHUNKS_PATH, "r", encoding="utf-8") as fp:
        for line in fp:
            line = line.strip()
            if not line:
                continue
            c = json.loads(line)
            src_cids[c["chunk_id"]] = c.get("text", "")

    def check(name, cond, detail=""):
        nonlocal ok
        print("%-58s %s  %s" % (name, "PASS" if cond else "FAIL", detail))
        if not cond:
            ok = False

    check("01 docs count == catalog", n_docs == len(src_docs),
          "db=%d src=%d" % (n_docs, len(src_docs)))
    check("02 chunks count == jsonl", n_chunks == len(src_cids),
          "db=%d src=%d" % (n_chunks, len(src_cids)))
    db_sha = {r["doc_id"]: r["sha256"] for r in sha_rows}
    check("03 doc_id + sha256 逐一对账", db_sha == src_docs)
    db_cids = {r["chunk_id"] for r in cid_rows}
    check("04 chunk_id 集合一致", db_cids == set(src_cids),
          "db=%d src=%d" % (len(db_cids), len(src_cids)))
    bad = [c for c in cid_rows if c["text"] != src_cids.get(c["chunk_id"])]
    check("05 全量 text 逐字节一致", not bad, "mismatch=%d" % len(bad))
    # GL 前缀保护
    gl = [c for c in db_cids if c.startswith("GL")]
    check("06 GL chunk 数量 976 保护", len(gl) == 976, "gl=%d" % len(gl))
    print("TOTAL:", "PASS" if ok else "FAIL")
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--verify-only", action="store_true")
    ap.add_argument("--export", default=None)
    args = ap.parse_args()

    if args.export:
        L.ensure_schema()
        L.sync_from_jsonl(verbose=True)
        p = L.export_jsonl(args.export)
        print("exported:", p)
        return

    if not args.verify_only:
        L.ensure_schema()
        A.ensure_auth_schema()
        r = L.sync_from_jsonl(verbose=True)
        print("sync:", r)

    ok = verify()
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
