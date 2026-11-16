#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""S5b 引用可核验率自动基准：指南段落反向出题 → 全链路 /qa → 自动评测。

三个阶段（顺序执行，可断点续跑）：
  --build-gold [N]   从 data/docs_gl/chunks.jsonl 按指南分层抽样 N 段，用 Ollama
                     （qwen2.5, temperature=0）反向出题，产出金标准 JSONL。
  --run              逐题 POST /qa（需 doc_retrieval.enabled=true），计算：
                     - 引用命中率（chunk / page / guideline 三级，反向出题强口径）
                     - 引用可核验率（弱口径：答案 2-gram 在被引段落中的覆盖率）
                     - 溯源覆盖率（带 guideline+page 真坐标的答案占比）
                     - Doc 路检索排名漏斗（独立 FAISS 查金标准段落排名）
  --report           由结果 JSONL 生成 markdown 报告 + 20% 专家抽检清单。

产出（均在 data/eval/，git 不跟踪，随变更单独备份）：
  golden_citation_qa.jsonl / citation_bench_results.jsonl / citation_bench_report.md

用法（服务器 conda med 环境，项目根目录）：
  python3.10 scripts/eval_citation_benchmark.py --build-gold 120
  python3.10 scripts/eval_citation_benchmark.py --run
  python3.10 scripts/eval_citation_benchmark.py --report

红线：本脚本只读生产索引/语料、只调 /qa 与 Ollama，不改任何生产代码与配置。
"""

import argparse
import json
import os
import random
import re
import sys
import time
import urllib.request

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHUNKS_PATH = os.path.join(BASE, "data", "docs_gl", "chunks.jsonl")
EVAL_DIR = os.path.join(BASE, "data", "eval")
GOLD_PATH = os.path.join(EVAL_DIR, "golden_citation_qa.jsonl")
RESULTS_PATH = os.path.join(EVAL_DIR, "citation_bench_results.jsonl")
REPORT_PATH = os.path.join(EVAL_DIR, "citation_bench_report.md")

OLLAMA_URL = "http://127.0.0.1:11434/api/generate"
QA_URL = "http://127.0.0.1:8000/qa"
BGE_QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："
SEED = 42

QGEN_PROMPT = (
    "你是临床指南出题专家。阅读下面这段临床指南原文，提出一个只能从该段落直接找到答案的临床问题。\n"
    "要求：\n"
    "1. 问题具体、有临床意义，像医生或患者真实会问的问题；\n"
    "2. 用疑问句改写，不要照抄原文句子，不要出现「这段/本文/该指南/上述/原文」等指代词；\n"
    "3. 只输出一行问题，不要任何解释、序号或引号。\n"
    "指南原文：\n{text}\n"
)

Q_CUES = ("？", "?", "吗", "如何", "怎么", "什么", "哪些", "是否", "为何", "为什么", "能否", "多久", "多少")


# ---------------------------------------------------------------- utilities

def log(msg):
    print("[%s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


def load_chunks():
    recs = []
    with open(CHUNKS_PATH, "r", encoding="utf-8") as fp:
        for line in fp:
            line = line.strip()
            if line:
                recs.append(json.loads(line))
    return recs


def gold_eligible(rec):
    """可出题段落：正文够长、非目录/页眉碎片。"""
    t = rec.get("text") or ""
    if len(t) < 80:
        return False
    if len(re.findall(r"[\u4e00-\u9fff]", t)) < 50:
        return False
    if re.search(r"…{4,}|\.{8,}", t):   # 目录点线
        return False
    return True


def clean_question(raw, text):
    """清洗模型输出：去序号/引号，取第一行；不合格返回 None。"""
    for line in (raw or "").splitlines():
        q = line.strip()
        q = re.sub(r"^[0-9０-９]+[.、)）:：]\s*", "", q)
        q = q.strip().strip("\"'“”‘’「」")
        if not (6 <= len(q) <= 60):
            continue
        if q in text:                    # 照抄原文
            continue
        if not any(c in q for c in Q_CUES):
            continue
        return q
    return None


def ollama_generate(prompt, model="qwen2.5", num_predict=128):
    body = json.dumps({
        "model": model,
        "prompt": prompt,
        "stream": False,
        "options": {"temperature": 0, "num_predict": num_predict},
    }).encode("utf-8")
    req = urllib.request.Request(OLLAMA_URL, data=body,
                                headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        out = json.loads(r.read().decode("utf-8"))
    return (out.get("response") or "").strip()


def _qa_cookie(host):
    """P1：/qa 需要登录态。优先环境变量 MG_EVAL_USER/MG_EVAL_PASS，
    否则读 data/eval/.eval_credentials（两行：用户名/密码）。失败返回空（将 401）。"""
    global _QA_COOKIE_CACHE
    if _QA_COOKIE_CACHE is not None:
        return _QA_COOKIE_CACHE
    _QA_COOKIE_CACHE = ""
    user, pw = os.environ.get("MG_EVAL_USER", ""), os.environ.get("MG_EVAL_PASS", "")
    if not user:
        for p in (os.path.join(EVAL_DIR, ".eval_credentials"),
                  os.path.join(BASE, "data", "admin_bootstrap.txt")):
            try:
                with open(p, "r", encoding="utf-8") as fp:
                    for line in fp:
                        line = line.strip()
                        if not line or line.startswith("#"):
                            continue
                        parts = line.split()
                        if len(parts) >= 2 and parts[-1] in ("admin", "user"):
                            user, pw = parts[0], parts[1]
                            break
                if user:
                    break
            except OSError:
                continue
    if not user:
        return ""
    base = host.rsplit("/qa", 1)[0]
    body = json.dumps({"username": user, "password": pw}).encode("utf-8")
    req = urllib.request.Request(base + "/auth/login", data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            sc = r.headers.get("Set-Cookie", "")
    except Exception:
        return ""
    for part in sc.split(";"):
        part = part.strip()
        if part.startswith("mg_sid="):
            _QA_COOKIE_CACHE = part
            break
    return _QA_COOKIE_CACHE


_QA_COOKIE_CACHE = None


def post_qa(question, host, timeout=180):
    body = json.dumps({"question": question, "user_level": "doctor"}).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    ck = _qa_cookie(host)
    if ck:
        headers["Cookie"] = ck
    req = urllib.request.Request(host, data=body, headers=headers)
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8"))
    return d, round(time.time() - t0, 2)


def bigrams(s):
    s = re.sub(r"\s+", "", s or "")
    return {s[i:i + 2] for i in range(len(s) - 1)} or set()


def support_of(answer, cited_text):
    """答案字符 2-gram 在被引文本中的覆盖率（0~1）。"""
    a = bigrams(answer)
    if not a:
        return 0.0
    return round(len(a & bigrams(cited_text)) / len(a), 4)


# ---------------------------------------------------------------- build-gold

def build_gold(n_total):
    os.makedirs(EVAL_DIR, exist_ok=True)
    recs = [r for r in load_chunks() if gold_eligible(r)]
    log("可出题段落 %d / %d" % (len(recs), len(load_chunks())))

    by_doc = {}
    for r in recs:
        by_doc.setdefault(r["guideline"], []).append(r)
    rng = random.Random(SEED)

    # 按指南轮流抽样，尽量均衡覆盖 6 篇
    picked = []
    pools = {g: rng.sample(v, len(v)) for g, v in by_doc.items()}
    keys = sorted(pools.keys())
    while len(picked) < n_total and any(pools[k] for k in keys):
        for k in keys:
            if pools[k] and len(picked) < n_total:
                picked.append(pools[k].pop())
    log("抽样 %d 段，指南分布：%s" % (
        len(picked),
        {k: sum(1 for p in picked if p["guideline"] == k) for k in keys}))

    gold = []
    for i, rec in enumerate(picked):
        q = None
        for attempt in range(3):
            try:
                raw = ollama_generate(QGEN_PROMPT.format(text=rec["text"][:1200]))
            except Exception as e:  # noqa: BLE001
                log("  出题异常 %s（%s）" % (rec["chunk_id"], e))
                time.sleep(2)
                continue
            q = clean_question(raw, rec["text"])
            if q:
                break
        if not q:
            log("  跳过（出题失败）%s" % rec["chunk_id"])
            continue
        gold.append({
            "qid": "Q%03d" % (len(gold) + 1),
            "question": q,
            "gold_chunk_id": rec["chunk_id"],
            "gold_doc_id": rec["doc_id"],
            "gold_guideline": rec["guideline"],
            "gold_page": rec["pdf_page"],
            "gold_page_end": rec.get("pdf_page_end"),
            "gold_section": rec.get("section") or "",
            "text_head": rec["text"][:100],
        })
        log("  [%s] %s  <- %s p%s" % (gold[-1]["qid"], q, rec["chunk_id"], rec["pdf_page"]))
        with open(GOLD_PATH, "a", encoding="utf-8") as fp:
            fp.write(json.dumps(gold[-1], ensure_ascii=False) + "\n")

    log("金标准完成：%d 题 → %s" % (len(gold), GOLD_PATH))
    return gold


# ---------------------------------------------------------------- run

def load_gold():
    gold = []
    with open(GOLD_PATH, "r", encoding="utf-8") as fp:
        for line in fp:
            line = line.strip()
            if line:
                gold.append(json.loads(line))
    return gold


def load_done_ids():
    """只把「无 error」的题算作已完成，失败题可在 --run 时重试。"""
    done = set()
    if os.path.exists(RESULTS_PATH):
        with open(RESULTS_PATH, "r", encoding="utf-8") as fp:
            for line in fp:
                line = line.strip()
                if line:
                    try:
                        r = json.loads(line)
                        if r.get("qid") and not r.get("error"):
                            done.add(r["qid"])
                    except Exception:  # noqa: BLE001
                        pass
    return done


class FaissFunnel:
    """Doc 路检索漏斗：与生产同款查询编码（BGE 前缀），只做 FAISS 排名。"""

    def __init__(self):
        self._ready = False

    def _ensure(self):
        if self._ready:
            return
        import numpy as np  # noqa: PLC0415
        import faiss  # noqa: PLC0415
        self._np, self._faiss = np, faiss
        self._index = faiss.read_index(os.path.join(BASE, "data/docs_gl/doc_faiss.index"))
        self._order = np.load(os.path.join(BASE, "data/docs_gl/chunk_ids.npy"))
        sys.path.insert(0, BASE)
        from utils.Embedding import LoadModel, encode_text  # noqa: PLC0415
        self._model, self._tok = LoadModel()
        self._encode = encode_text
        self._ready = True

    def rank_of(self, query, gold_chunk_id, k=50):
        """S6a：与生产同款多变体查询（expand_queries），取金标准在各变体中的最好排名。"""
        self._ensure()
        from utils.doc_retrieval import effective_settings, expand_queries  # noqa: PLC0415
        try:
            variants = expand_queries(query, effective_settings()) or [query]
        except Exception:  # noqa: BLE001
            variants = [query]
        best = None
        for v in variants:
            q = self._np.asarray(
                self._encode(self._model, self._tok, BGE_QUERY_PREFIX + v),
                dtype=self._np.float32)
            self._faiss.normalize_L2(q)
            _, I = self._index.search(q, k=min(k, int(self._index.ntotal)))
            for rank, row in enumerate(I[0]):
                if row >= 0 and str(self._order[row]) == gold_chunk_id:
                    r = rank + 1
                    best = r if best is None else min(best, r)
                    break
        return best


def run_bench(limit=None, host=None):
    host = host or QA_URL
    gold = load_gold()
    if limit:
        gold = gold[:limit]
    done = load_done_ids()
    todo = [g for g in gold if g["qid"] not in done]
    log("金标准 %d 题，已完成 %d，本轮 %d" % (len(gold), len(done), len(todo)))
    if not todo:
        return

    chunks = {r["chunk_id"]: r for r in load_chunks()}
    funnel = FaissFunnel()

    # 前置：确认 Doc 路开着（traceability 键存在）
    probe, _ = post_qa(todo[0]["question"], host)
    if "traceability" not in probe:
        sys.exit("ABORT：/qa 响应无 traceability 键 —— 请先打开 "
                 "config/intent_routing.yaml 的 doc_retrieval.enabled=true（YAML 热生效）")

    for g in todo:
        rec = {
            "qid": g["qid"], "question": g["question"],
            "gold_chunk_id": g["gold_chunk_id"],
            "gold_guideline": g["gold_guideline"], "gold_page": g["gold_page"],
        }
        try:
            resp, lat = post_qa(g["question"], host)
            tr = resp.get("traceability") or []
            doc_entries = [t for t in tr if t.get("doc")]
            real_cites = [t for t in doc_entries if t.get("guideline")]
            cited_ids = [t.get("doc") for t in doc_entries]
            answer = resp.get("answer") or ""

            cited_text = "".join(
                chunks[t["doc"]]["text"] for t in doc_entries
                if t.get("doc") in chunks)
            rec.update({
                "hit_chunk": g["gold_chunk_id"] in cited_ids,
                "hit_page": any(
                    t.get("guideline") == g["gold_guideline"]
                    and t.get("page") == g["gold_page"] for t in real_cites),
                "hit_doc": any(
                    t.get("guideline") == g["gold_guideline"] for t in real_cites),
                "covered": len(real_cites) > 0,
                "support": support_of(answer, cited_text),
                "support_gold": support_of(
                    answer, chunks.get(g["gold_chunk_id"], {}).get("text", "")),
                "cited": [
                    {k: t.get(k) for k in ("doc", "guideline", "page", "section", "score")}
                    for t in doc_entries],
                "answer_head": answer[:120],
                "intent": resp.get("intent_label") or resp.get("intent"),
                "latency_s": lat,
                "faiss_rank": None,
            })
            try:
                rec["faiss_rank"] = funnel.rank_of(g["question"], g["gold_chunk_id"])
            except Exception as e:  # noqa: BLE001
                rec["faiss_rank_err"] = "%s" % e
        except Exception as e:  # noqa: BLE001
            rec["error"] = "%s: %s" % (type(e).__name__, e)
        with open(RESULTS_PATH, "a", encoding="utf-8") as fp:
            fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
        log("  [%s] hit(chunk/page/doc)=%s/%s/%s rank=%s sup=%.2f %.1fs %s" % (
            rec["qid"], rec.get("hit_chunk"), rec.get("hit_page"), rec.get("hit_doc"),
            rec.get("faiss_rank"), rec.get("support") or 0.0,
            rec.get("latency_s") or 0.0, rec.get("error") or ""))

    log("基准运行完成 → %s" % RESULTS_PATH)


# ---------------------------------------------------------------- report

def _rate(rows, key):
    vals = [r.get(key) for r in rows if key in r]
    return (sum(1 for v in vals if v) / len(vals)) if vals else 0.0


def build_report():
    gold = {g["qid"]: g for g in load_gold()}
    by_qid = {}
    with open(RESULTS_PATH, "r", encoding="utf-8") as fp:
        for line in fp:
            line = line.strip()
            if line:
                r = json.loads(line)
                by_qid[r.get("qid")] = r          # 同 qid 保留最后一次（重试覆盖）
    rows = list(by_qid.values())
    ok = [r for r in rows if not r.get("error")]
    n = len(ok)

    lines = []
    a = lines.append
    a("# 引用可核验率自动基准报告（S5b）")
    a("")
    a("- 生成时间：%s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    a("- 金标准：指南段落反向出题 %d 题（qwen2.5 temperature=0，seed=%d）" % (len(gold), SEED))
    a("- 链路：POST /qa（doc_retrieval.enabled=true，user_level=doctor，KG+Doc 双路融合）")
    a("- 语料：data/docs_gl/（6 篇糖尿病/高血压指南，976 段落）")
    a("")
    a("## 1. 总体指标（n=%d，另有 %d 题执行失败）" % (n, len(rows) - n))
    a("")
    a("| 指标 | 口径 | 结果 |")
    a("|---|---|---|")
    a("| 引用命中率（段落级） | 引用含出题金标准段落 chunk_id | **%.1f%%** |" % (100 * _rate(ok, "hit_chunk")))
    a("| 引用命中率（页级） | 引用含同指南同页码段落 | %.1f%% |" % (100 * _rate(ok, "hit_page")))
    a("| 引用命中率（指南级） | 引用含同指南任一段落 | %.1f%% |" % (100 * _rate(ok, "hit_doc")))
    a("| 溯源覆盖率 | 至少 1 条带 guideline+page 的引用 | %.1f%% |" % (100 * _rate(ok, "covered")))
    if n:
        sups = [r.get("support") or 0.0 for r in ok]
        sups_g = [r.get("support_gold") or 0.0 for r in ok]
        a("| 引用支撑度（弱口径） | 答案 2-gram 在被引段落覆盖率 | 均值 %.3f，≥0.2 占 %.1f%% |" % (
            sum(sups) / n, 100 * sum(1 for s in sups if s >= 0.2) / n))
        a("| 金标准段落支撑度 | 答案 2-gram 在出题段落覆盖率 | 均值 %.3f |" % (sum(sups_g) / n))
        lats = [r.get("latency_s") or 0.0 for r in ok]
        a("| 延迟 | /qa 全链路 | 均值 %.1fs，最大 %.1fs |" % (sum(lats) / n, max(lats)))
    a("")
    a("> 引用可核验率（强口径）= 段落级引用命中率；弱口径 = 引用支撑度 ≥0.2 的比例。")
    a("> 页级/指南级放宽口径用于诊断「找对文献但段落不唯一」的情况。")
    a("")

    a("## 2. Doc 路检索漏斗（金标准段落的 FAISS 排名）")
    a("")
    ranks = [r["faiss_rank"] for r in ok if r.get("faiss_rank")]
    missing = [r for r in ok if r.get("faiss_rank") is None and "faiss_rank_err" not in r]
    if ranks:
        a("| 排名区间 | 占比 |")
        a("|---|---|")
        for lo, hi in ((1, 1), (2, 5), (6, 10), (11, 20), (21, 50)):
            cnt = sum(1 for r in ranks if lo <= r <= hi)
            a("| top %s | %.1f%% |" % (("1" if lo == hi else "%d-%d" % (lo, hi)), 100 * cnt / n))
        a("| 未进 top50 | %.1f%% |" % (100 * len(missing) / n))
        a("")
        a("中位排名：%s；进入 top5 比例：%.1f%%" % (
            sorted(ranks)[len(ranks) // 2], 100 * sum(1 for r in ranks if r <= 5) / n))
    a("")

    a("## 3. 分指南明细")
    a("")
    a("| 指南 | n | 段落命中 | 页命中 | 指南命中 | 覆盖率 | 支撑度均值 |")
    a("|---|---|---|---|---|---|---|")
    by_g = {}
    for r in ok:
        by_g.setdefault(r.get("gold_guideline") or "?", []).append(r)
    for g in sorted(by_g):
        rs = by_g[g]
        sups = [r.get("support") or 0.0 for r in rs]
        a("| %s | %d | %.0f%% | %.0f%% | %.0f%% | %.0f%% | %.3f |" % (
            g, len(rs), 100 * _rate(rs, "hit_chunk"), 100 * _rate(rs, "hit_page"),
            100 * _rate(rs, "hit_doc"), 100 * _rate(rs, "covered"),
            sum(sups) / len(sups)))
    a("")

    a("## 4. 未命中样例（供人工分析，最多 15 条）")
    a("")
    misses = [r for r in ok if not r.get("hit_chunk")]
    for r in misses[:15]:
        g = gold.get(r["qid"], {})
        cites = " ; ".join(
            "%s p%s" % (c.get("guideline", "?"), c.get("page"))
            for c in (r.get("cited") or []) if c.get("guideline")) or "（无真坐标引用）"
        a("- **%s** %s" % (r["qid"], r["question"]))
        a("  - 金标准：%s · 第 %s 页（%s）" % (
            g.get("gold_guideline", "?"), g.get("gold_page", "?"), r["gold_chunk_id"]))
        a("  - 实际引用：%s" % cites)
    if not misses:
        a("（无未命中样例）")
    a("")

    a("## 5. 专家抽检清单（20%%，seed=%d）" % SEED)
    a("")
    a("抽检对象 = 自动判定的人工复核：核对「金标准段落是否真的支撑问题答案」与「引用是否支撑答案」。")
    a("")
    rng = random.Random(SEED + 1)
    sample = rng.sample(ok, max(1, int(len(ok) * 0.2))) if ok else []
    a("| qid | 问题 | 自动判定（段落命中） | 金标准段落 |")
    a("|---|---|---|---|")
    for r in sample:
        a("| %s | %s | %s | %s p%s |" % (
            r["qid"], r["question"][:40], "命中" if r.get("hit_chunk") else "未命中",
            r.get("gold_guideline", "?"), r.get("gold_page")))
    a("")
    a("---")
    a("复现命令：`python3.10 scripts/eval_citation_benchmark.py --report`")
    a("结果文件：`data/eval/citation_bench_results.jsonl`（逐题）")

    with open(REPORT_PATH, "w", encoding="utf-8") as fp:
        fp.write("\n".join(lines) + "\n")
    log("报告已生成 → %s（%d 行）" % (REPORT_PATH, len(lines)))


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description="S5b 引用可核验率自动基准")
    ap.add_argument("--build-gold", type=int, nargs="?", const=120, default=None,
                    metavar="N", help="反向出题生成金标准（默认 120 题）")
    ap.add_argument("--run", action="store_true", help="跑全链路基准")
    ap.add_argument("--report", action="store_true", help="生成 markdown 报告")
    ap.add_argument("--limit", type=int, default=None, help="--run 只跑前 N 题（调试）")
    ap.add_argument("--host", default=None, help="/qa 地址（默认 http://127.0.0.1:8000/qa）")
    ap.add_argument("--gold", default=None,
                    help="金标准文件名（默认 golden_citation_qa.jsonl；净化集传 golden_citation_qa_clean.jsonl）")
    ap.add_argument("--results", default=None,
                    help="结果文件名（默认 citation_bench_results.jsonl；净化集传 citation_bench_results_clean.jsonl）")
    args = ap.parse_args()

    global GOLD_PATH, RESULTS_PATH
    if args.gold:
        GOLD_PATH = os.path.join(EVAL_DIR, args.gold)
    if args.results:
        RESULTS_PATH = os.path.join(EVAL_DIR, args.results)

    if args.build_gold is not None:
        os.makedirs(EVAL_DIR, exist_ok=True)
        if os.path.exists(GOLD_PATH):
            os.remove(GOLD_PATH)          # 金标准可重建，结果文件才断点续跑
        build_gold(args.build_gold)
    if args.run:
        run_bench(limit=args.limit, host=args.host)
    if args.report:
        build_report()
    if not (args.build_gold is not None or args.run or args.report):
        ap.print_help()


if __name__ == "__main__":
    main()
