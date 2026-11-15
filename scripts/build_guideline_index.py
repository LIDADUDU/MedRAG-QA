"""S5b 离线构建：临床指南 PDF → 带页码坐标段落库 + 独立 Doc FAISS（data/docs_gl/）。

用法（仓库根目录、conda med 环境）：
    /home/yxxxzy/miniconda3/envs/med/bin/python3.10 scripts/build_guideline_index.py

红线（写死在本脚本约定里）：
  ① 不触碰 data/faiss_index/（KG 老索引）与 data/docs/（S5a knowledge.json 索引，留作消融对照）；
  ② 产出全部落 data/docs_gl/（git 不跟踪，需另行备份）；
  ③ 编码复用 utils/Embedding（与 KG 路同一编码器）；bge 查询指令前缀在 doc_retrieval.py 查询侧，构建侧不加；
  ④ 不写 Neo4j、不重启服务。

段落记录字段（traceability / 前端 isCitation 消费）：
  chunk_id / doc_id / guideline / pdf_page / pdf_page_end / printed_page /
  section / text / n_chars / has_figure / source

中文期刊 PDF 四坑处理（2026-11-15 讨论定）：
  - 双栏串读：按 bbox 分左右栏，栏内按 y 排序；
  - 页眉页脚：页面上下 8% 且短文本/期刊特征行 → 过滤，页码数字收进 printed_page；
  - 跨页段落：同 section 内按块顺序流入 chunk，自然跨页（chunk 记 pdf_page~pdf_page_end）；
  - 插图页：文本 < 120 字且含图片 → 整页排除并记录（has_figure，不进索引）。
"""
import datetime
import hashlib
import json
import os
import re
import sys

import faiss
import numpy as np
import pymupdf

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from utils.Embedding import LoadModel, encode_text  # noqa: E402

GUIDELINE_DIR = "data/guidelines"
OUT_DIR = "data/docs_gl"
BATCH_PRINT = 500
MAX_CHUNK_CHARS = 600
MIN_CHUNK_CHARS = 40

# 稳定 doc_id + 展示名（文件名含全角括号，不进 doc_id）
DOCS = [
    {"file": "中国糖尿病防治指南（2024版）.pdf", "doc_id": "GL-DM-2024",
     "guideline": "中国糖尿病防治指南（2024版）"},
    {"file": "国家基层糖尿病防治管理指南（2025）.pdf", "doc_id": "GL-DM-BASE-2025",
     "guideline": "国家基层糖尿病防治管理指南（2025）"},
    {"file": "国家基层高血压防治管理指南2025版.pdf", "doc_id": "GL-HTN-2025",
     "guideline": "国家基层高血压防治管理指南2025版"},
    {"file": "糖尿病合并高血压患者管理指南.pdf", "doc_id": "GL-DM-HTN",
     "guideline": "糖尿病合并高血压患者管理指南"},
    {"file": "中国糖尿病足防治实践指南（Ⅱ）.pdf", "doc_id": "GL-DM-FOOT",
     "guideline": "中国糖尿病足防治实践指南（Ⅱ）"},
    {"file": "中国糖尿病行为与生活方式干预指南（2024版）.pdf", "doc_id": "GL-DM-LIFE",
     "guideline": "中国糖尿病行为与生活方式干预指南（2024版）"},
]

RE_HEADER = re.compile(
    r"(中华|中国|杂志|期刊|实用|DOI|doi|万方|维普|版权|Copyright|通信作者|corresponding|Vol\.|No\.|卷|期|©)"
)
RE_BARE_NUM = re.compile(r"第?\s*(\d{1,4})\s*页?")
RE_HEADING = re.compile(
    r"^(第[一二三四五六七八九十百\d]{1,3}[章节部篇]|[一二三四五六七八九十]{1,3}、|"
    r"（[一二三四五六七八九十\d]{1,3}）|\d{1,2}(\.\d{1,2}){0,2}\s+\S|"
    r"推荐(意见)?\s*[:：]?\s*\d+|【?推荐(意见)?\s*\d+】?|"
    r"附录\s*[A-Z一二三四五六七八九十\d]{0,3}|[表图]\s*\d+)"
)


def norm_text(s: str) -> str:
    return re.sub(r"[^0-9A-Za-z一-鿿]", "", s or "")


def extract_page(page):
    """单页 → (过滤后有序文本块, 打印页码, 图片数, 文本总长)。"""
    w, h = page.rect.width, page.rect.height
    d = page.get_text("dict")
    n_img = len(page.get_images(full=True))
    blocks = []
    for b in d.get("blocks", []):
        if b.get("type") != 0:
            continue
        x0, y0, x1, y1 = b["bbox"]
        text = "".join(
            sp["text"] for ln in b.get("lines", []) for sp in ln.get("spans", [])
        ).strip()
        if not text:
            continue
        blocks.append({"bbox": (x0, y0, x1, y1), "text": text})

    printed = None
    kept = []
    for b in blocks:
        x0, y0, x1, y1 = b["bbox"]
        t = b["text"]
        top = y1 < h * 0.08
        bottom = y0 > h * 0.92
        if top or bottom:
            m = RE_BARE_NUM.fullmatch(t.strip())
            if bottom and m:
                printed = m.group(1)
                continue
            if len(t) < 80 or RE_HEADER.search(t):
                continue
        kept.append(b)

    # 双栏排序：左右各有 ≥2 块且覆盖大部分块 → 左栏先、栏内按 y
    mid = w / 2
    left = [b for b in kept if b["bbox"][2] <= mid * 1.1]
    right = [b for b in kept if b["bbox"][0] >= mid * 0.9]
    if len(left) >= 2 and len(right) >= 2 and len(left) + len(right) >= len(kept) * 0.7:
        ordered = sorted(left, key=lambda b: b["bbox"][1]) + \
                  sorted(right, key=lambda b: b["bbox"][1])
    else:
        ordered = sorted(kept, key=lambda b: (b["bbox"][1], b["bbox"][0]))

    total_chars = sum(len(b["text"]) for b in ordered)
    return ordered, printed, n_img, total_chars


def is_heading(text: str) -> bool:
    t = text.strip()
    if not t or len(t) > 45:
        return False
    # 参考文献条目不是标题：「1. 张三，李四. 题目…」
    if re.match(r"^\d{1,2}\.\s*[\u4e00-\u9fff]{2,4}[，,、]", t):
        return False
    return bool(RE_HEADING.match(t))


def build_flow(doc):
    """逐页抽块 → 段落流 [(text, pdf_page, is_heading)]；插图页整页排除。"""
    path = os.path.join(GUIDELINE_DIR, doc["file"])
    pdf = pymupdf.open(path)
    flow = []
    page_texts = {}
    figure_pages = []
    n_pages = pdf.page_count
    for pno in range(n_pages):
        page = pdf[pno]
        blocks, printed, n_img, n_chars = extract_page(page)
        pdf_page = pno + 1
        if n_img >= 1 and n_chars < 120:
            figure_pages.append(pdf_page)
            continue
        page_texts[pdf_page] = "\n".join(b["text"] for b in blocks)
        for b in blocks:
            flow.append((b["text"], pdf_page, is_heading(b["text"])))
    pdf.close()
    return flow, page_texts, figure_pages, n_pages


def flow_to_chunks(doc, flow, page_texts):
    """段落流 → 带坐标 chunk；同 section 聚合、跨页自然合并、600 字封顶。"""
    chunks = []
    buf, buf_pages, section = [], set(), ""
    chunk_seq = 0
    gid = doc["doc_id"].replace("GL-", "").split("-")[0] + doc["doc_id"].split("-")[-1][:4]
    doc_ord = "GL%02d" % (DOCS.index(doc) + 1)

    def flush():
        nonlocal buf, buf_pages, chunk_seq
        text = "\n".join(buf).strip()
        if len(norm_text(text)) >= MIN_CHUNK_CHARS:
            chunk_seq += 1
            ps, pe = min(buf_pages), max(buf_pages)
            chunks.append({
                "chunk_id": "%s-p%03d-c%02d" % (doc_ord, ps, chunk_seq),
                "doc_id": doc["doc_id"],
                "guideline": doc["guideline"],
                "pdf_page": ps,
                "pdf_page_end": pe,
                "printed_page": None,
                "section": section,
                "text": text,
                "n_chars": len(text),
                "has_figure": False,
                "source": "guidelines",
            })
        buf, buf_pages = [], set()

    for text, page, heading in flow:
        if heading:
            if buf and sum(len(t) for t in buf) >= MIN_CHUNK_CHARS:
                flush()
            section = text.strip()
            buf.append(text)
            buf_pages.add(page)
            continue
        buf.append(text)
        buf_pages.add(page)
        if sum(len(t) for t in buf) >= MAX_CHUNK_CHARS:
            flush()
    if buf:
        flush()

    # printed_page 回填（取起始页页脚数字；不阻断构建）
    return chunks


def attach_printed_pages(chunks, printed_map):
    for c in chunks:
        p = printed_map.get(c["pdf_page"])
        if p:
            c["printed_page"] = p
    return chunks


def embed_chunks(chunks, model, tokenizer):
    vecs = []
    for i, c in enumerate(chunks):
        v = encode_text(model, tokenizer, c["text"])[0]
        vecs.append(v)
        if (i + 1) % BATCH_PRINT == 0:
            print("embedded %d/%d" % (i + 1, len(chunks)), flush=True)
    arr = np.asarray(vecs, dtype=np.float32)
    faiss.normalize_L2(arr)
    return arr


def validate_pages(chunks, page_texts_by_doc):
    ok = bad = 0
    for c in chunks:
        key = norm_text(c["text"])[:10]
        pages = page_texts_by_doc[c["doc_id"]]
        alltext = norm_text("".join(
            pages.get(p, "") for p in range(c["pdf_page"], c["pdf_page_end"] + 1)
        ))
        if key and key in alltext:
            ok += 1
        else:
            bad += 1
            if bad <= 5:
                print("ASSERT_FAIL", c["chunk_id"], c["text"][:30].replace("\n", " "))
    total = ok + bad
    return {"assert_ok": ok, "assert_fail": bad,
            "pass_rate": round(ok / total, 4) if total else 0.0}


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    t0 = datetime.datetime.now()
    all_chunks, page_texts_by_doc = [], {}
    docs_meta, printed_map = [], {}

    for doc in DOCS:
        flow, page_texts, figure_pages, n_pages = build_flow(doc)
        page_texts_by_doc[doc["doc_id"]] = page_texts
        chunks = flow_to_chunks(doc, flow, page_texts)
        all_chunks.extend(chunks)
        path = os.path.join(GUIDELINE_DIR, doc["file"])
        with open(path, "rb") as fp:
            sha = hashlib.sha256(fp.read()).hexdigest()
        docs_meta.append({
            "doc_id": doc["doc_id"], "guideline": doc["guideline"],
            "file": doc["file"], "sha256": sha, "n_pages": n_pages,
            "n_chunks": len(chunks), "figure_pages": figure_pages,
        })
        print("%s: pages=%d chunks=%d figure_pages=%d"
              % (doc["doc_id"], n_pages, len(chunks), len(figure_pages)), flush=True)

    print("total chunks:", len(all_chunks), flush=True)
    vstats = validate_pages(all_chunks, page_texts_by_doc)
    print("page_assert:", vstats, flush=True)

    model, tokenizer = LoadModel()
    arr = embed_chunks(all_chunks, model, tokenizer)
    chunk_ids = [c["chunk_id"] for c in all_chunks]
    index = faiss.IndexFlatIP(arr.shape[1])
    index.add(arr)
    faiss.write_index(index, os.path.join(OUT_DIR, "doc_faiss.index"))
    np.save(os.path.join(OUT_DIR, "chunk_ids.npy"), np.asarray(chunk_ids))

    with open(os.path.join(OUT_DIR, "chunks.jsonl"), "w", encoding="utf-8") as fp:
        for c in all_chunks:
            fp.write(json.dumps(c, ensure_ascii=False) + "\n")
    with open(os.path.join(OUT_DIR, "docs_meta.json"), "w", encoding="utf-8") as fp:
        json.dump(docs_meta, fp, ensure_ascii=False, indent=2)

    meta = {
        "built_at": t0.strftime("%Y-%m-%d %H:%M:%S"),
        "finished_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": "data/guidelines/ (6 篇糖尿病/高血压指南，MANIFEST.sha256)",
        "n_chunks": len(all_chunks),
        "dim": int(arr.shape[1]),
        "index": "IndexFlatIP (L2-normalized, cosine)",
        "encoder": "utils/Embedding.LoadModel + encode_text (bge-large-zh-v1.5)",
        "chunking": "block-flow by section, max %d chars, figure pages excluded" % MAX_CHUNK_CHARS,
        "page_assert": vstats,
        "docs": docs_meta,
    }
    with open(os.path.join(OUT_DIR, "BUILD_META.json"), "w", encoding="utf-8") as fp:
        json.dump(meta, fp, ensure_ascii=False, indent=2)
    print("index ntotal:", index.ntotal, flush=True)
    print("DONE", flush=True)


if __name__ == "__main__":
    main()
