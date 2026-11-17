# -*- coding: utf-8 -*-
"""质检门回填（S8-P8e 第 3 件）：对存量 LB 文档计算 text_damaged 并写库。

数据源：library.db chunks 表的**原始文本**（若已同步为清洗后文本，则 ill 信号
已销毁，仅剩 ascii_soup 可判——所以本脚本须在同步覆盖前跑）。
GL 镜像文档恒 0（基准保护）。默认 dry-run，--apply 才写库。

用法（仓库根目录、conda med 环境）：
    python3.10 scripts/backfill_quality.py            # dry-run 预览
    python3.10 scripts/backfill_quality.py --apply    # 写库
"""
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from utils import library_db as libdb  # noqa: E402
from utils.text_sanitize import assess_texts  # noqa: E402


def main():
    apply = "--apply" in sys.argv
    libdb.ensure_schema()
    with libdb._db() as conn:
        rows = conn.execute(
            "SELECT doc_id, guideline, text FROM chunks ORDER BY doc_id, chunk_seq"
        ).fetchall()
    by_doc = {}
    for r in rows:
        by_doc.setdefault(r["doc_id"], []).append(r["text"] or "")

    n_flag = 0
    for doc_id, texts in sorted(by_doc.items()):
        if doc_id.startswith("GL"):
            verdict = {"text_damaged": 0, "damaged_ratio": 0.0, "reasons": ["baseline-protected"]}
        else:
            verdict = assess_texts(texts)
        if verdict["text_damaged"]:
            n_flag += 1
            print("[damaged] %s ratio=%.2f kept=%.2f reasons=%s"
                  % (doc_id, verdict["damaged_ratio"], verdict.get("kept_ratio", 1.0),
                     verdict["reasons"]))
        if apply and not doc_id.startswith("GL"):
            with libdb._db() as conn:
                conn.execute(
                    "UPDATE docs SET text_damaged=?, updated_at=datetime('now','localtime') "
                    "WHERE doc_id=?",
                    (verdict["text_damaged"], doc_id))
                conn.commit()
    print("%s: docs=%d damaged=%d" % ("APPLIED" if apply else "DRY-RUN",
                                      len(by_doc), n_flag))


if __name__ == "__main__":
    main()
