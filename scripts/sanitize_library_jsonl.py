# -*- coding: utf-8 -*-
"""存量 LB 段乱码清洗（一次性迁移，S8-P8e 第 2 件）。

顺序不可颠倒：先对**剔除前**原始文本做损伤评估留档（quality_report.json，
供质检门回填用——剔除会销毁损伤信号）→ 再对 LB* 段 text 过 strip_garble。
GL 镜像段（doc_id 以 GL 开头）一字节不动（与 data/docs_gl/ 基准逐字节同源铁律）。
幂等：重复运行对已清洗段零改动。

用法（仓库根目录、conda med 环境）：
    /home/yxxxzy/miniconda3/envs/med/bin/python3.10 scripts/sanitize_library_jsonl.py
"""
import fcntl
import json
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from utils.text_sanitize import assess_texts, strip_garble  # noqa: E402

CHUNKS = os.path.join(ROOT, "data", "library", "chunks.jsonl")
LOCK = os.path.join(ROOT, "data", "library", ".ingest.lock")
REPORT = os.path.join(ROOT, "data", "library", "quality_report.json")


def main():
    lockfp = open(LOCK, "a+")
    fcntl.flock(lockfp, fcntl.LOCK_EX)
    try:
        with open(CHUNKS, "r", encoding="utf-8") as fp:
            rows = [json.loads(line) for line in fp if line.strip()]

        by_doc = {}
        for r in rows:
            if (r.get("doc_id") or "").startswith("LB"):
                by_doc.setdefault(r["doc_id"], []).append(r)

        report = {}
        n_changed = 0
        for doc_id, rs in sorted(by_doc.items()):
            # ① 评估（剔除前原始文本）
            report[doc_id] = assess_texts([r.get("text") or "" for r in rs])
            report[doc_id]["guideline"] = rs[0].get("guideline", "")
            # ② 剔除（只动 LB 段）
            for r in rs:
                old = r.get("text") or ""
                new = strip_garble(old)
                if new != old:
                    r["text"] = new
                    if isinstance(r.get("n_chars"), int):
                        r["n_chars"] = max(0, r["n_chars"] - (len(old) - len(new)))
                    n_changed += 1

        staging = os.path.join(os.path.dirname(CHUNKS), ".chunks.jsonl.staging")
        with open(staging, "w", encoding="utf-8", newline="\n") as fp:
            for r in rows:
                fp.write(json.dumps(r, ensure_ascii=False) + "\n")
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(staging, CHUNKS)

        with open(REPORT, "w", encoding="utf-8") as fp:
            json.dump(report, fp, ensure_ascii=False, indent=2)

        n_damaged = sum(1 for v in report.values() if v["text_damaged"])
        print("LB docs=%d  清洗段=%d  报告=%s" % (len(by_doc), n_changed, REPORT))
        print("初步损伤判定（待质检门回填）: damaged=%d/%d" % (n_damaged, len(report)))
        for doc_id, v in sorted(report.items()):
            if v["text_damaged"]:
                print("  [damaged] %s %s ratio=%.2f reasons=%s"
                      % (doc_id, v.get("guideline", "")[:20], v["damaged_ratio"], v["reasons"]))
    finally:
        fcntl.flock(lockfp, fcntl.LOCK_UN)
        lockfp.close()


if __name__ == "__main__":
    main()
