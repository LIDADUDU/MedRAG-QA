#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""S4 grounding 档 1 离线回放（s4_grounding_design.md §5 验证清单 1）。

用 data/eval/spotcheck_pack_24.json 的 answer_full + cited[].text 直接喂
utils.review 的 grounding 核心，零 LLM 成本、零线上影响。语料口径 =
data/docs_gl/chunks.jsonl（GL 976 段，只读）。

硬断言（离线原型已验证的预期）：
  Q003 / Q005 命中；Q114 / Q098 / Q060 不误报；Q090 / Q056 诚实拒答豁免。
其余案件只报表格（含已知噪声：Q037 免责句假阳性、Q080/Q013/Q086/Q077 少量噪声）。
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils.review import (  # noqa: E402
    DEFAULT_REVIEW, GROUNDING_DEFAULTS, _grounding_core, _hits,
)

PACK = "data/eval/spotcheck_pack_24.json"


def honest_refusal(answer: str) -> bool:
    head = (answer or "")[: int(DEFAULT_REVIEW["refusal_head_chars"])]
    return bool(_hits(head, DEFAULT_REVIEW["honest_refusal_patterns"]))


def main() -> int:
    pack = json.load(open(PACK, encoding="utf-8"))
    g = dict(GROUNDING_DEFAULTS)
    g["enabled"] = True
    rows = {}
    for c in pack:
        answer = c.get("answer_full", "")
        cited = [x.get("text", "") for x in (c.get("cited") or [])]
        rows[c["qid"]] = _grounding_core(
            answer, cited, bool(c.get("short_circuit")), honest_refusal(answer), g)

    print("qid   status   n_sent  low  unsup  ooc  excluded")
    for q in sorted(rows):
        r = rows[q]
        print("%-5s %-8s %5d %5d %6d %4d  %s" % (
            q, r["status"], r.get("n_sentences", 0),
            len(r.get("low_support_sentences") or []),
            len(r.get("unsupported_entities") or []),
            len(r.get("out_of_corpus_entities") or []),
            json.dumps(r.get("excluded") or {}, ensure_ascii=False)))

    fail = []

    def chk(name: str, cond: bool, detail: str = "") -> None:
        print(("PASS " if cond else "FAIL ") + name + (" | " + detail if detail else ""))
        if not cond:
            fail.append(name)

    r3, r5 = rows["Q003"], rows["Q005"]
    chk("Q003 L1+L2 命中", r3["status"] == "warn" and
        len(r3["low_support_sentences"]) >= 3 and
        len(r3["out_of_corpus_entities"]) >= 2,
        "low=%d unsup=%d ooc=%d" % (len(r3["low_support_sentences"]),
                                    len(r3["unsupported_entities"]),
                                    len(r3["out_of_corpus_entities"])))
    chk("Q005 实体命中（氯吡格雷）",
        r5["status"] == "warn" and bool(r5["unsupported_entities"] + r5["out_of_corpus_entities"]),
        "unsup=%s ooc=%s" % (r5["unsupported_entities"], r5["out_of_corpus_entities"]))
    for q in ("Q114", "Q098", "Q060"):
        r = rows[q]
        chk(q + " 不误报", r["status"] == "pass",
            "low=%d unsup=%d ooc=%d" % (len(r["low_support_sentences"]),
                                        len(r["unsupported_entities"]),
                                        len(r["out_of_corpus_entities"])))
    for q in ("Q090", "Q056"):
        chk(q + " 诚实拒答豁免", rows[q]["status"] == "skipped",
            rows[q].get("reason", ""))

    print("=== 已知噪声（原型 §3 预期，仅报表格不作断言）===")
    for q in ("Q037", "Q013", "Q080", "Q086", "Q077", "Q064", "Q097", "Q118"):
        r = rows[q]
        print("%-5s status=%-8s low=%d unsup=%s ooc=%s" % (
            q, r["status"], len(r.get("low_support_sentences") or []),
            r.get("unsupported_entities"), r.get("out_of_corpus_entities")))

    print()
    if fail:
        print("REPLAY_FAIL:", ", ".join(fail))
        return 1
    print("REPLAY_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
