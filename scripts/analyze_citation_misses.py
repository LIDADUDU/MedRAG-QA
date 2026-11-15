#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""基准结果归因分析（一次性分析脚本，读 data/eval/citation_bench_results.jsonl）。"""
import json
from collections import Counter

rows = [json.loads(l) for l in open("data/eval/citation_bench_results.jsonl", encoding="utf-8") if l.strip()]
by = {}
for r in rows:
    by[r["qid"]] = r
rows = list(by.values())
miss = [r for r in rows if not r.get("hit_chunk")]
print("total", len(rows), "miss", len(miss))

cats = {"D_无引用(拒答/短路)": [], "C_引同指南他段(冗余替代)": [],
        "B_检索入围但没引用": [], "A_检索未召回(top50无)": []}
for r in miss:
    real = [c for c in (r.get("cited") or []) if c.get("guideline")]
    if not real:
        cats["D_无引用(拒答/短路)"].append(r)
    elif r.get("hit_doc"):
        cats["C_引同指南他段(冗余替代)"].append(r)
    elif r.get("faiss_rank") is not None and r["faiss_rank"] <= 20:
        cats["B_检索入围但没引用"].append(r)
    else:
        cats["A_检索未召回(top50无)"].append(r)
for k, v in cats.items():
    print("%s: %d  %s" % (k, len(v), [r["qid"] for r in v]))

alt_ok = [r for r in miss if (r.get("support") or 0) >= 0.2]
print("miss 中 support>=0.2 (替代引用可核验):", len(alt_ok), [r["qid"] for r in alt_ok])
print("修正口径 命中+替代: %.1f%%" % (
    100 * (sum(1 for r in rows if r.get("hit_chunk")) + len(alt_ok)) / len(rows)))

zero = [r for r in rows if (r.get("support") or 0) < 0.02]
print("\nsupport<0.02 的题:", len(zero))
for r in zero[:10]:
    print("  %s | %s | %s" % (r["qid"], r["question"][:26],
                              (r.get("answer_head") or "")[:70].replace("\n", " ")))

same_page = [r for r in miss if r.get("hit_page")]
print("\n同页不同段 miss:", len(same_page), [r["qid"] for r in same_page])
print("\n意图分布:", dict(Counter(r.get("intent") for r in rows)))

# rank<=20 未进引用（B 类）明细
print("\nB 类明细（rank<=20 但没被引用）:")
for r in cats["B_检索入围但没引用"]:
    print("  %s rank=%s | %s | cited=%s" % (
        r["qid"], r.get("faiss_rank"), r["question"][:24],
        [(c.get("guideline", "")[:8], c.get("page")) for c in (r.get("cited") or [])]))
