"""S5b 离线构建：临床指南 PDF → 带页码坐标段落库 + 独立 Doc FAISS（data/docs_gl/）。

用法（仓库根目录、conda med 环境）：
    /home/yxxxzy/miniconda3/envs/med/bin/python3.10 scripts/build_guideline_index.py

红线（写死在本脚本约定里）：
  ① 不触碰 data/faiss_index/（KG 老索引）与 data/docs/（S5a knowledge.json 索引，留作消融对照）；
  ② 产出全部落 data/docs_gl/（git 不跟踪，需另行备份）；
  ③ 编码复用 utils/Embedding（与 KG 路同一编码器）；bge 查询指令前缀在 doc_retrieval.py 查询侧，构建侧不加；
  ④ 不写 Neo4j、不重启服务。

段落记录字段（traceability / 前端 isCitation 消费）：
  chunk_id / doc_id / guideline / pdf / pdf_page / pdf_page_end / printed_page /
  section / text / n_chars / has_figure / source
  （pdf = data/guidelines/ 下的文件名，供前端拼「点击跳转 PDF 对应页」链接）

中文期刊 PDF 四坑处理（2026-11-15 讨论定）：
  - 双栏串读：按 bbox 分左右栏，栏内按 y 排序；
  - 页眉页脚：页面上下 8% 且短文本/期刊特征行 → 过滤，页码数字收进 printed_page；
  - 跨页段落：同 section 内按块顺序流入 chunk，自然跨页（chunk 记 pdf_page~pdf_page_end）；
  - 插图页：文本 < 120 字且含图片 → 整页排除并记录（has_figure，不进索引）。

S5d 段落格式清洗（2026-11-15 用户拍板）：
  PDF 文本层带原排版痕迹（硬断行 / ［263］文献角标 / 字体私有区乱码 / 异常空格），
  统一在 chunk 切定 + 页码断言之后净化 text/section，再编码入索引——
  切段边界与 chunk_id 保持不变（引用基准金标准依赖 ID 稳定）。

S6a 全角归一（2026-11-15 提召回复盘补课）：
  GL04/GL06 等 PDF 字体把拉丁字母/数字存成全角（ＧＬＰ￣１ＲＡ、２型）且用
  Yi 区假标点（ꎬꎮꎻ）代替逗号句号——查询侧是半角，向量天然对不上。
  clean_text 增补：假标点映射 → ￣连字符归一 → NFKC 全角转半角，再走角标
  剥除（NFKC 会把［］转成 []，故顺序必须在角标规则之前）；norm_text 同步
  NFKC，保证页码断言两侧口径一致。依旧不动 chunk_id。
"""
import datetime
import hashlib
import json
import os
import re
import sys
import unicodedata

import faiss
import numpy as np
import pymupdf

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from utils.Embedding import LoadModel, encode_text  # noqa: E402

GUIDELINE_DIR = "data/guidelines"
# 可选 argv[1] 覆盖产出目录（staging 重建 → mv 原子替换用）
OUT_DIR = sys.argv[1] if len(sys.argv) > 1 else "data/docs_gl"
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
    # 注意：保持「全角字母/数字被剥掉」的原始口径——MIN_CHUNK_CHARS 过滤依赖它
    # 的历史行为，改了会挪动 chunk 边界、破坏金标准 ID（S6a 实测 976→988）。
    return re.sub(r"[^0-9A-Za-z一-鿿]", "", s or "")


def norm_key(s: str) -> str:
    """页码断言专用：NFKC 归一后再走 norm_text，与 clean_text 后的 chunk 同口径。"""
    return norm_text(unicodedata.normalize("NFKC", s or ""))


# ---- S5d 段落格式清洗：在 chunk 切定后净化，不改 chunk_id ----
RE_CITE = re.compile(
    r"[［\[]\s*\d{1,4}(?:\s*[-–—⁃~～]\s*\d{1,4})?"
    r"(?:\s*[，,、]\s*\d{1,4}(?:\s*[-–—⁃~～]\s*\d{1,4})?)*\s*[］\]]"
)
# 参考文献类型标签［J］［M］［EB/OL］——仅此形态剥除；
# ［血糖水平>13.9 mmol/L…］［如钠⁃葡萄糖…］类正文注释保留不动
RE_CITE_TYPE = re.compile(
    r"[［\[]\s*(?:[JMDCNSPZ]|EB|DB)(?:\s*/\s*(?:OL|CD))?\s*[］\]]", re.IGNORECASE
)
RE_PUA = re.compile(r"[\ue000-\uf8ff\ufeff\ufffd\u00ad]")
# GL04/GL06 字体把中文标点存进 Yi 区（U+A3AC/A3AE/A3BB），映射回真标点
_RE_WEIRD_PUNCT = str.maketrans({"ꎬ": "，", "ꎮ": "。", "ꎻ": "；"})
_CJK = r"\u4e00-\u9fff\u3400-\u4dbf\u3000-\u303f\uff00-\uffef"
RE_SPACES = re.compile(r"[ \t　]{2,}")
RE_CJK_SPACE = re.compile(r"(?<=[" + _CJK + r"])[ \t　]+(?=[" + _CJK + r"])")


def _is_cjk(ch: str) -> bool:
    return bool(re.match("[" + _CJK + "]", ch))


def clean_text(s: str) -> str:
    """单段文本净化：乱码/假标点 → 全角归一 → 去文献角标 → 硬断行合并 → 空格归一。"""
    if not s:
        return s
    s = RE_PUA.sub("", s)        # PDF 字体私有区乱码 / 替换符 / 软连字符
    s = s.translate(_RE_WEIRD_PUNCT)                     # ꎬꎮꎻ → ，。；
    s = s.replace("￣", "-")                              # 全角横线当连字符用的场景
    s = unicodedata.normalize("NFKC", s)                 # 全角字母/数字/括号 → 半角
    s = RE_CITE.sub("", s)       # [263]［264， 265］[933-935]类文献角标
    s = RE_CITE_TYPE.sub("", s)  # [J]［EB/OL］类文献类型标签
    out = ""
    for p in (part.strip() for part in s.split("\n")):
        if not p:
            continue
        if not out:
            out = p
            continue
        # 中文接中文直接连；涉及拉丁/数字侧补一个空格保住词界
        out += p if (_is_cjk(out[-1]) and _is_cjk(p[0])) else " " + p
    out = RE_SPACES.sub(" ", out)
    out = RE_CJK_SPACE.sub("", out)   # 「维格列 」类夹在汉字间的残留空格
    return out.strip()


def clean_chunks(chunks):
    """切定后的 chunk 统一净化 text/section（chunk_id / 页码不动）。"""
    for c in chunks:
        c["text"] = clean_text(c["text"])
        c["section"] = clean_text(c.get("section") or "")
        c["n_chars"] = len(c["text"])
    return chunks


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
                "pdf": doc["file"],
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
        key = norm_key(c["text"])[:10]
        pages = page_texts_by_doc[c["doc_id"]]
        alltext = norm_key("".join(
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

    # S5d：页码断言（基于原文）通过后再净化文本，chunk_id 保持不变
    clean_chunks(all_chunks)
    n_marker = sum(1 for c in all_chunks if RE_CITE.search(c["text"]) or RE_PUA.search(c["text"]))
    print("cleanup done; chunks still with markers/PUA:", n_marker, flush=True)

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
        "text_cleanup": "S5d: strip PUA/citation-markers, join hard line-breaks, normalize spaces (post-chunk, ids stable)",
        "page_assert": vstats,
        "docs": docs_meta,
    }
    with open(os.path.join(OUT_DIR, "BUILD_META.json"), "w", encoding="utf-8") as fp:
        json.dump(meta, fp, ensure_ascii=False, indent=2)
    print("index ntotal:", index.ntotal, flush=True)
    print("DONE", flush=True)


if __name__ == "__main__":
    main()
