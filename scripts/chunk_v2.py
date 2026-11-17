"""P0 原型：指南 PDF 结构化解析 + 语义单元分块（v2，第二轮修正）。

定位：并行产出到 data/docs_gl_v2/，**不触碰** data/docs_gl/（976 段金标准）。
本阶段只做提取/分块/质检/对照报告，不编码、不建 FAISS（等 RAG/KG 路线定了再说）。

v2 设计（2026-11-17 探查定 + 首轮对照报告修正）：
  1. 行级过滤：页眉页脚按行 bbox 过滤（v1 按 block 过滤，跨页眉带 block 漏进正文）；
     期刊页眉页码行「·1112 ·」剥前缀/整行丢弃；
  2. TOC 清洗：点线引导行（……… 17）丢弃；**紧邻点线行的换行残段一并丢弃**；
     点线行多的页上，短、无句读、标题形态的行按 TOC 残段后缀白名单丢弃；
  3. 结构解析：标题四级（第X章 / 一、 / （一） / 1.2.3 空格可选）→ section 栈；
     附录/参考文献/缩略语 作 L1；标题行与正文同行黏连时按句读剥离；
  4. 格式自适应单元切分（6 篇三形态）：
     - list_grade   (GL-DM-2024)：数字列表项为原子单元，行尾（A）~（E）→ evidence_grade
     - rec_opinion  (GL-DM-FOOT)：推荐意见N：…（推荐强度：X，证据等级：Y）整条为单元，
       吸收其后 证据摘要/推荐说明 等续段
     - key_point    (GL-DM-LIFE)：要点：·xxx（证据X级）按 · 拆子弹
     - prose        (其余 3 篇)：段落为单元，短段合并 200~600 字
  5. 后处理顺序（照 v1 惯例）：先在原文上做页码断言 → 再 clean_text 净化 →
     抽等级/合并过短/超长句切 → ID 赋值。过短单元**并入前邻不丢内容**。
  6. 质检门：页码断言、TOC 泄漏、内容覆盖率、长度分布、等级抽取率、新旧对照样例。

用法（仓库根目录、conda med 环境）：
    /home/yxxxzy/miniconda3/envs/med/bin/python3.10 scripts/chunk_v2.py
"""
import datetime
import json
import os
import re
import sys
import unicodedata

import pymupdf

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")))
from utils.text_sanitize import strip_garble  # noqa: E402  共享乱码剔除（PUA+异体字游程）

GUIDELINE_DIR = "data/guidelines"
OUT_DIR = sys.argv[1] if len(sys.argv) > 1 else "data/docs_gl_v2"
OLD_CHUNKS = "data/docs_gl/chunks.jsonl"

MAX_UNIT_CHARS = 800      # 超长单元句边界切分
MERGE_MIN = 200           # prose 短段合并目标下限
MERGE_MAX = 600           # prose 合并目标上限
MIN_UNIT_CHARS = 40       # 与 v1 同口径；过短并入前邻（不丢内容）

DOCS = [
    {"file": "中国糖尿病防治指南（2024版）.pdf", "doc_id": "GL-DM-2024",
     "guideline": "中国糖尿病防治指南（2024版）", "profile": "list_grade"},
    {"file": "国家基层糖尿病防治管理指南（2025）.pdf", "doc_id": "GL-DM-BASE-2025",
     "guideline": "国家基层糖尿病防治管理指南（2025）", "profile": "prose"},
    {"file": "国家基层高血压防治管理指南2025版.pdf", "doc_id": "GL-HTN-2025",
     "guideline": "国家基层高血压防治管理指南2025版", "profile": "prose"},
    {"file": "糖尿病合并高血压患者管理指南.pdf", "doc_id": "GL-DM-HTN",
     "guideline": "糖尿病合并高血压患者管理指南", "profile": "prose"},
    {"file": "中国糖尿病足防治实践指南（Ⅱ）.pdf", "doc_id": "GL-DM-FOOT",
     "guideline": "中国糖尿病足防治实践指南（Ⅱ）", "profile": "rec_opinion"},
    {"file": "中国糖尿病行为与生活方式干预指南（2024版）.pdf", "doc_id": "GL-DM-LIFE",
     "guideline": "中国糖尿病行为与生活方式干预指南（2024版）", "profile": "key_point"},
]

# ---- 清洗正则（v1 S5d/S6a 口径）----
RE_HEADER = re.compile(
    r"(中华|中国|杂志|期刊|实用|DOI|doi|万方|维普|版权|Copyright|通信作者|corresponding|Vol\.|No\.|卷|期|©)"
)
RE_BARE_NUM = re.compile(r"第?\s*(\d{1,4})\s*页?")
RE_DOTLEADER = re.compile(r"[\.\…‥・·]{3,}\s*\d{1,3}\s*$")
RE_RUNHEAD = re.compile(r"^[·•∙‧]\s*\d{1,4}\s*[·•∙‧]?\s*")   # 「·1112 ·」期刊页眉页码
RE_SENT_END = re.compile(r"[。！？；;]\s*$|[（(]\s*[ABCDE]\s*[）)]\s*[。.]?\s*$|[）)]\s*$")
RE_CITE = re.compile(
    r"[［\[]\s*\d{1,4}(?:\s*[-–—⁃~～]\s*\d{1,4})?"
    r"(?:\s*[，,、]\s*\d{1,4}(?:\s*[-–—⁃~～]\s*\d{1,4})?)*\s*[］\]]"
)
RE_CITE_TYPE = re.compile(
    r"[［\[]\s*(?:[JMDCNSPZ]|EB|DB)(?:\s*/\s*(?:OL|CD))?\s*[］\]]", re.IGNORECASE
)
# PUA/异体字剔除已收口到 utils.text_sanitize.strip_garble（单一正则来源）
_RE_WEIRD_PUNCT = str.maketrans({"ꎬ": "，", "ꎮ": "。", "ꎻ": "；"})
_CJK = r"⺀-〿㐀-䶿一-鿿豈-﫿！-￯"
RE_SPACES = re.compile(r"[ \t　]{2,}")
RE_CJK_SPACE = re.compile(r"(?<=[" + _CJK + r"])[ \t　]+(?=[" + _CJK + r"])")


def _is_cjk(ch: str) -> bool:
    return bool(re.match("[" + _CJK + "]", ch))


def norm_text(s: str) -> str:
    return re.sub(r"[^0-9A-Za-z一-鿿]", "", s or "")


def norm_key(s: str) -> str:
    return norm_text(unicodedata.normalize("NFKC", s or ""))


def clean_text(s: str) -> str:
    if not s:
        return s
    s = strip_garble(s)   # PUA 方框 + 异体字游程（共享规则）
    s = s.translate(_RE_WEIRD_PUNCT)
    s = s.replace("￣", "-")
    s = unicodedata.normalize("NFKC", s)
    s = RE_CITE.sub("", s)
    s = RE_CITE_TYPE.sub("", s)
    out = ""
    for p in (part.strip() for part in s.split("\n")):
        if not p:
            continue
        if not out:
            out = p
            continue
        out += p if (_is_cjk(out[-1]) and _is_cjk(p[0])) else " " + p
    out = RE_SPACES.sub(" ", out)
    out = RE_CJK_SPACE.sub("", out)
    return out.strip()


# ---- 标题与单元识别 ----
RE_H1 = re.compile(r"^第[一二三四五六七八九十百\d]{1,3}[章节部篇]")
RE_H2 = re.compile(r"^[一二三四五六七八九十]{1,3}、")
RE_H3 = re.compile(r"^（[一二三四五六七八九十]{1,3}）")
RE_H4 = re.compile(r"^\d{1,2}(?:\s*\.\s*\d{1,2}){1,3}\s+[一-鿿]")
RE_H1B = re.compile(r"^\d{1,2}\s+[一-鿿]{5,20}$")   # 「1 糖尿病行为与生活方式」式章标题
RE_APPX = re.compile(r"^(附录\s*[A-Z一二三四五六七八九十\d]{0,3}|参考文献|缩略语|索引)")
RE_LIST = re.compile(r"^\d{1,2}[.、](?!\s*\d)")      # 排除「1. 5 mmol」小数
RE_RECITEM = re.compile(r"推荐(意见|建议|条)\s*\d+\s*[:：]")
RE_KEYPOINT = re.compile(r"^要点\s*[:：]\s*")
RE_BULLET = re.compile(r"^[·•∙‧]\s*")
RE_REFITEM = re.compile(r"^\d{1,2}\.\s*[一-鿿]{2,4}[，,、]")
# TOC 残段后缀白名单（点线行多的页上，短/无句读/标题形态行的收尾词）
RE_TOC_SUFFIX = re.compile(
    r"(的|管理|防治|治疗|诊断|预防|干预|共识|指南|标准|要点|策略|流程|评估|监测|教育|"
    r"分级|附录|参考文献|缩略语|要点提示|流行病学|综合控制|生活方式|心理压力)$"
)
# 推荐续段标记（吸收进推荐单元）
RE_REC_CONT = re.compile(r"^(证据摘要|推荐说明|证据评价|推荐依据|推荐理由|注\s*[:：])")

# 行尾证据等级
RE_GRADE_TAIL = re.compile(r"[（(]\s*([ABCDE])\s*[）)]\s*[。.]?\s*$")
RE_GRADE_EVID = re.compile(r"[（(]\s*证据\s*([ABCDE12][a-c]?)\s*级\s*[）)]")
RE_GRADE_FULL = re.compile(
    r"[（(]\s*推荐强度\s*[:：]\s*(强|弱|极强|中等|GPS)\s*[，,、]\s*证据等级\s*[:：]\s*([一-鿿A-Za-z]+)\s*[）)]"
)


def classify_heading(t: str):
    """返回标题层级 1-4，非标题返回 None。"""
    if not t or RE_REFITEM.match(t):
        return None
    if RE_H1.match(t) and len(t) <= 40:
        return 1
    if RE_APPX.match(t) and len(t) <= 30:
        return 1
    if RE_H2.match(t) and len(t) <= 25 and "。" not in t[:25]:
        return 2
    if RE_H3.match(t) and len(t) <= 15:
        return 3
    if RE_H4.match(t) and len(t) <= 30 and "。" not in t:
        return 4
    if RE_H1B.match(t) and len(t) <= 25:
        return 2
    return None


def split_line_markers(text: str):
    """行内拆分：推荐意见N：/ 要点：/ · 弹；列表项续拆（句读/空白后的新编号）。
    PDF 换行常把标题和内容、多个列表项黏在同一行。"""
    parts = re.split(r"(?=(?:推荐(?:意见|建议|条)\s*\d+\s*[:：]|要点\s*[:：]|[·•∙‧]\s*))", text)
    out = []
    for p in (x.strip() for x in parts if x.strip()):
        if RE_LIST.match(p):
            out.extend(x for x in re.split(r"(?<=[\s。！？；])(?=\d{1,2}[.、](?!\s*\d))", p) if x.strip())
        else:
            out.append(p)
    return out


def extract_grade(unit_text: str):
    meta = {}
    m = RE_GRADE_FULL.search(unit_text)
    if m:
        meta["rec_strength"] = m.group(1)
        meta["evidence_level"] = m.group(2)
    m = RE_GRADE_EVID.search(unit_text)
    if m and "evidence_level" not in meta:
        meta["evidence_level"] = m.group(1)
    m = RE_GRADE_TAIL.search(unit_text)
    if m:
        meta["evidence_grade"] = m.group(1)
    return meta


# ---- 页面 → 行流 ----
def extract_lines(page):
    """单页 → (过滤后有序行, 打印页码, 图片数, 文本总长, 点线行数)。
    行级过滤修 v1 block 级漏网；TOC 换行残段（行后紧跟点线行）一并丢弃。"""
    w, h = page.rect.width, page.rect.height
    d = page.get_text("dict")
    n_img = len(page.get_images(full=True))
    raw = []   # 保留原始阅读顺序，供「残段+点线行」配对
    for b in d.get("blocks", []):
        if b.get("type") != 0:
            continue
        for ln in b.get("lines", []):
            spans = ln.get("spans", [])
            txt = "".join(sp["text"] for sp in spans).strip()
            if not txt:
                continue
            fs = max((sp.get("size", 0) for sp in spans), default=0)
            bold = any(
                "Bold" in (sp.get("font") or "") or "黑" in (sp.get("font") or "")
                or "Hei" in (sp.get("font") or "")
                for sp in spans
            )
            raw.append({
                "text": txt, "fs": round(fs, 1), "bold": bold,
                "bbox": ln.get("bbox", b["bbox"]), "bb": b["bbox"],
            })

    n_dots = sum(1 for l in raw if RE_DOTLEADER.search(l["text"]))
    printed = None
    kept = []
    for i, ln in enumerate(raw):
        t = ln["text"]
        if RE_DOTLEADER.search(t):
            continue
        # TOC 换行残段：下一行是点线行、本行无句读 → 丢
        if (i + 1 < len(raw) and RE_DOTLEADER.search(raw[i + 1]["text"])
                and not RE_SENT_END.search(t) and len(t) <= 40):
            continue
        # 「·1112 ·」期刊页眉页码：整行只有页码 → 丢；页码+正文黏连 → 剥前缀
        m = RE_RUNHEAD.match(t)
        if m:
            t = t[m.end():].strip()
            if not t:
                continue
        # TOC 页残段后缀（仅点线行多的页）：短/无句读/标题形态
        if n_dots >= 5 and len(t) <= 30 and not RE_SENT_END.search(t) \
                and classify_heading(t) and RE_TOC_SUFFIX.search(t):
            continue
        ln = dict(ln)
        ln["text"] = t
        # 行级页眉页脚（v1 block 级的修复点）
        x0, y0, x1, y1 = ln["bbox"]
        top = y1 < h * 0.08
        bottom = y0 > h * 0.92
        if top or bottom:
            m = RE_BARE_NUM.fullmatch(t.strip())
            if bottom and m:
                printed = m.group(1)
                continue
            if len(t) < 80 or RE_HEADER.search(t):
                continue
        kept.append(ln)

    # 双栏排序（v1 同款）：按 block 聚合再排
    blocks = {}
    for ln in kept:
        key = tuple(round(v, 1) for v in ln["bb"])
        blocks.setdefault(key, []).append(ln)
    bl = list(blocks.items())
    mid = w / 2
    left = [(bb, lns) for bb, lns in bl if bb[2] <= mid * 1.1]
    right = [(bb, lns) for bb, lns in bl if bb[0] >= mid * 0.9]
    if len(left) >= 2 and len(right) >= 2 and len(left) + len(right) >= len(bl) * 0.7:
        ordered = sorted(left, key=lambda x: x[0][1]) + sorted(right, key=lambda x: x[0][1])
    else:
        ordered = sorted(bl, key=lambda x: (x[0][1], x[0][0]))

    lines_out = []
    n_chars = 0
    prev_bb = None
    for bb, lns in ordered:
        for ln in lns:
            ln2 = dict(ln)
            ln2["new_block"] = prev_bb is None or bb != prev_bb
            prev_bb = bb
            lines_out.append(ln2)
            n_chars += len(ln2["text"])
    return lines_out, printed, n_img, n_chars, n_dots


def build_line_flow(doc):
    path = os.path.join(GUIDELINE_DIR, doc["file"])
    pdf = pymupdf.open(path)
    flow = []
    page_texts = {}
    figure_pages = []
    toc_pages = []
    printed_map = {}
    n_pages = pdf.page_count
    for pno in range(n_pages):
        page = pdf[pno]
        lines, printed, n_img, n_chars, n_dots = extract_lines(page)
        pdf_page = pno + 1
        if printed:
            printed_map[pdf_page] = printed
        if n_img >= 1 and n_chars < 120:
            figure_pages.append(pdf_page)
            continue
        if n_dots >= 5:
            toc_pages.append(pdf_page)
        page_texts[pdf_page] = "\n".join(l["text"] for l in lines)
        for ln in lines:
            flow.append((ln["text"], pdf_page, ln["new_block"]))
    pdf.close()
    return flow, page_texts, figure_pages, toc_pages, printed_map, n_pages


# ---- 行流 → 语义单元 ----
def flow_to_units(doc, flow):
    profile = doc["profile"]
    gid_prefix = "GL%02d" % (DOCS.index(doc) + 1)
    stack = {}
    units = []
    buf = []
    buf_pages = set()
    buf_type = "paragraph"
    buf_meta = {}

    def cur_section():
        return [stack[k] for k in sorted(stack)]

    def flush():
        nonlocal buf, buf_pages, buf_type, buf_meta
        if not buf:
            return
        text = "\n".join(buf).strip()
        pages = sorted(buf_pages) if buf_pages else [0]
        utype, meta = buf_type, dict(buf_meta)
        buf, buf_pages = [], set()
        buf_type, buf_meta = "paragraph", {}
        if not text:
            return
        units.append({
            "unit_type": utype,
            "section_path": cur_section(),
            "raw_text": text,          # 页码断言用原文
            "text": text,
            "pdf_page": pages[0],
            "pdf_page_end": pages[-1],
            "meta": meta,
        })

    def push_seg(seg, page, is_new_block):
        nonlocal buf, buf_type, buf_meta
        # 标题？
        hl = classify_heading(seg)
        if hl:
            flush()
            for lv in [k for k in stack if k > hl]:
                del stack[lv]
            stack[hl] = seg
            return
        # 单元起点
        start = None
        m = RE_KEYPOINT.match(seg)
        if m:
            rest = seg[m.end():].strip()
            if not rest:
                return          # 纯「要点：」标记行，不产单元
            seg = rest
            start = "key_point"
        elif RE_RECITEM.search(seg):
            start = "recommendation"
        elif RE_BULLET.match(seg):
            if profile == "key_point" and stack:
                seg = RE_BULLET.sub("", seg).strip()
                if not seg:
                    return
                start = "key_point"
        elif RE_LIST.match(seg) and len(seg) > 15:
            start = "list_item"
        # 推荐续段吸收
        if buf and buf_type == "recommendation" and RE_REC_CONT.match(seg):
            buf.append(seg)
            buf_pages.add(page)
            return
        if start and buf:
            flush()
        if start:
            buf_type = start
        # 非 paragraph 单元的块边界收口（防吞并后文；句尾/行尾等级视为收口）
        if is_new_block and buf and buf_type != "paragraph":
            prev = buf[-1]
            if not (buf_type in ("list_item", "recommendation")
                    and not RE_SENT_END.search(prev)
                    and sum(len(x) for x in buf) < MERGE_MAX):
                flush()
        # prose 段落：块边界即段落边界
        if profile == "prose" and is_new_block and buf_type == "paragraph" and buf:
            flush()
        if not buf:
            buf_pages.add(page)
        buf.append(seg)
        buf_pages.add(page)

    for text, page, is_new_block in flow:
        for seg in split_line_markers(text):
            push_seg(seg, page, is_new_block)
    flush()
    return units


def postprocess_units(units):
    """净化 → 抽等级 → 过短并入前邻 → 超长句切 → 元数据/ID。"""
    for u in units:
        u["text"] = clean_text(u["raw_text"])
        u["meta"].update(extract_grade(u["text"]))
        m = RE_RECITEM.search(u["text"])
        if m:
            rec = re.search(r"推荐(?:意见|建议|条)\s*\d+", u["text"])
            if rec:
                u["meta"]["rec_id"] = rec.group(0)
        if u["section_path"] and "参考文献" in u["section_path"][-1]:
            u["unit_type"] = "reference"

    # 过短并入前邻（不丢内容）
    merged = []
    for u in units:
        if merged and (len(norm_text(u["text"])) < MIN_UNIT_CHARS
                       or len(norm_text(merged[-1]["text"])) < MIN_UNIT_CHARS):
            prev = merged[-1]
            prev["text"] = (prev["text"] + "\n" + u["text"]).strip()
            prev["raw_text"] = (prev["raw_text"] + "\n" + u["raw_text"]).strip()
            prev["pdf_page_end"] = max(prev["pdf_page_end"], u["pdf_page_end"])
            for k, v in u["meta"].items():
                prev["meta"].setdefault(k, v)
        else:
            merged.append(u)

    # prose/paragraph 短段合并
    out = []
    for u in merged:
        if (out and u["unit_type"] == "paragraph" and out[-1]["unit_type"] == "paragraph"
                and out[-1]["section_path"] == u["section_path"]
                and len(out[-1]["text"]) < MERGE_MIN
                and len(out[-1]["text"]) + len(u["text"]) <= MERGE_MAX):
            prev = out[-1]
            prev["text"] = prev["text"] + "\n" + u["text"]
            prev["raw_text"] = prev["raw_text"] + "\n" + u["raw_text"]
            prev["pdf_page_end"] = max(prev["pdf_page_end"], u["pdf_page_end"])
            for k, v in u["meta"].items():
                prev["meta"].setdefault(k, v)
        else:
            out.append(u)

    # 超长句边界切分（meta 随母单元）；无句读文本（英文参考文献等）硬回退切
    final = []
    for u in out:
        if len(u["text"]) <= MAX_UNIT_CHARS:
            final.append(u)
            continue
        sents = re.split(r"(?<=[。！？；])|(?<=\.\s)", u["text"])
        part = []
        for s in sents:
            while len(s) > MAX_UNIT_CHARS:      # 单句仍超长 → 硬切
                if part:
                    final.append(_split_unit(u, "\n".join(part)))
                    part = []
                final.append(_split_unit(u, s[:MAX_UNIT_CHARS]))
                s = s[MAX_UNIT_CHARS:]
            if not s:
                continue
            if part and sum(len(x) for x in part) + len(s) > MAX_UNIT_CHARS:
                final.append(_split_unit(u, "\n".join(part)))
                part = []
            part.append(s)
        if part:
            final.append(_split_unit(u, "\n".join(part)))

    for i, u in enumerate(final, 1):
        u["chunk_id"] = "%s-u%04d" % (u.get("_gid", "GL"), i)
        u["n_chars"] = len(u["text"])
        u["section"] = " > ".join(u["section_path"]) if u["section_path"] else ""
    return final


def _split_unit(u, text):
    d = {k: v for k, v in u.items() if k != "raw_text"}
    d["text"] = text.strip()
    d["raw_text"] = d["text"]   # 断言在前序阶段已完成，此处占位
    return d


# ---- 质检 ----
def qc_assert(units):
    ok = bad = 0
    for u in units:
        key = norm_key(u["raw_text"])[:10]
        if not key:
            ok += 1        # 纯符号行（◇◆§ 等）无字母数字可断言，视为通过
            continue
        alltext = norm_key("".join(
            u["_page_texts"].get(p, "")
            for p in range(u["pdf_page"], u["pdf_page_end"] + 1)
        ))
        if key in alltext:
            ok += 1
        else:
            bad += 1
            if bad <= 5:
                print("ASSERT_FAIL", u.get("chunk_id", "?"), u["raw_text"][:30].replace("\n", " "))
    return ok, bad


def qc_stats(units, page_texts, figure_pages, toc_pages):
    toc_leak = 0
    grade_cnt = 0
    type_cnt = {}
    lens = []
    u_chars = 0
    for u in units:
        type_cnt[u["unit_type"]] = type_cnt.get(u["unit_type"], 0) + 1
        lens.append(u["n_chars"])
        u_chars += len(norm_key(u["text"]))
        if u["meta"].get("evidence_grade") or u["meta"].get("evidence_level"):
            grade_cnt += 1
        if RE_DOTLEADER.search(u["text"]):
            toc_leak += 1
    p_chars = sum(len(norm_key(t)) for t in page_texts.values())
    lens_sorted = sorted(lens)
    return {
        "toc_leak": toc_leak,
        "graded_units": grade_cnt,
        "type_dist": type_cnt,
        "len_min": lens_sorted[0] if lens_sorted else 0,
        "len_p50": lens_sorted[len(lens_sorted) // 2] if lens_sorted else 0,
        "len_max": lens_sorted[-1] if lens_sorted else 0,
        "n_units": len(units),
        "coverage": round(u_chars / p_chars, 4) if p_chars else 0.0,
        "figure_pages": figure_pages,
        "toc_pages": toc_pages,
    }


# ---- 新旧对照样例 ----
def old_chunks_by_pages(pages):
    rows = []
    if not os.path.exists(OLD_CHUNKS):
        return rows
    for line in open(OLD_CHUNKS, encoding="utf-8"):
        r = json.loads(line)
        if any(r["pdf_page"] <= p <= r.get("pdf_page_end", r["pdf_page"]) for p in pages):
            rows.append(r)
    return rows


def write_report(out_dir, all_units_by_doc, qc_by_doc, old_stats):
    lines = []
    lines.append("# P0 分块 v2 对照报告（%s，第 2 轮）" % datetime.datetime.now().strftime("%Y-%m-%d %H:%M"))
    lines.append("")
    lines.append("> 并行产出，data/docs_gl/ 金标准未动。本阶段无向量/无索引，只做提取分块。")
    lines.append("")
    lines.append("## 总览（新 v2 vs 旧 v1）")
    lines.append("")
    lines.append("| doc | profile | 旧段数 | 新单元 | 新均长 | 等级单元 | 断言 | 覆盖率 | TOC泄漏 |")
    lines.append("|---|---|---|---|---|---|---|---|---|")
    for doc in DOCS:
        q = qc_by_doc[doc["doc_id"]]
        old_n = old_stats.get(doc["doc_id"], {}).get("n", 0)
        avg = round(sum(u["n_chars"] for u in all_units_by_doc[doc["doc_id"]]) / max(q["n_units"], 1))
        lines.append("| %s | %s | %d | %d | %d | %d | %.1f%% | %.1f%% | %d |" % (
            doc["doc_id"], doc["profile"], old_n, q["n_units"], avg,
            q["graded_units"], q["pass_rate"] * 100, q["coverage"] * 100, q["toc_leak"]))
    lines.append("")
    lines.append("## 质检门")
    lines.append("")
    for doc in DOCS:
        q = qc_by_doc[doc["doc_id"]]
        lines.append("### %s (%s)" % (doc["doc_id"], doc["profile"]))
        lines.append("- 页码断言: %d/%d (%.1f%%)；TOC 泄漏: %d；内容覆盖率: %.1f%%" % (
            q["assert_ok"], q["assert_ok"] + q["assert_fail"], q["pass_rate"] * 100,
            q["toc_leak"], q["coverage"] * 100))
        lines.append("- 单元类型: %s；长度 min/p50/max = %d/%d/%d" % (
            q["type_dist"], q["len_min"], q["len_p50"], q["len_max"]))
        lines.append("- 图页: %d，TOC 页: %s" % (len(q["figure_pages"]), q["toc_pages"]))
        lines.append("")

    lines.append("## 新旧对照样例")
    samples = [
        ("GL-DM-2024", [1, 2], "TOC 目录污染（旧版把目录行当正文+section）"),
        ("GL-DM-2024", [5], "列表项 + 行尾（A）证据等级"),
        ("GL-DM-FOOT", [2, 3], "推荐意见N 整条单元（强度+等级）"),
        ("GL-DM-LIFE", [2], "要点块 · 弹拆分"),
    ]
    for did, pages, why in samples:
        lines.append("### %s p%s —— %s" % (did, pages, why))
        lines.append("")
        lines.append("**旧 v1：**")
        olds = [r for r in old_chunks_by_pages(pages) if r["doc_id"] == did]
        if not olds:
            lines.append("- （无）")
        for r in olds[:4]:
            lines.append("- `%s` section=「%s」" % (r["chunk_id"], (r.get("section") or "")[:38]))
            lines.append("  > %s" % r["text"][:150].replace("\n", " "))
        lines.append("")
        lines.append("**新 v2：**")
        news = [u for u in all_units_by_doc[did]
                if any(u["pdf_page"] <= p <= u["pdf_page_end"] for p in pages)]
        if not news:
            lines.append("- （该页无可展示单元——TOC 页已清洗）")
        for u in news[:6]:
            gbits = {k: v for k, v in u["meta"].items()
                     if k in ("evidence_grade", "evidence_level", "rec_strength", "rec_id")}
            lines.append("- `%s` [%s] %s" % (u["chunk_id"], u["unit_type"], gbits or ""))
            lines.append("  - 章节: %s" % (u["section"][:60] or "（无）"))
            lines.append("  > %s" % u["text"][:150].replace("\n", " "))
        lines.append("")

    with open(os.path.join(out_dir, "report.md"), "w", encoding="utf-8") as fp:
        fp.write("\n".join(lines))
    return "\n".join(lines)


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    t0 = datetime.datetime.now()
    all_units_by_doc = {}
    qc_by_doc = {}
    meta_docs = []

    for doc in DOCS:
        flow, page_texts, figure_pages, toc_pages, printed_map, n_pages = build_line_flow(doc)
        units = flow_to_units(doc, flow)
        for u in units:
            u["_gid"] = "GL%02d" % (DOCS.index(doc) + 1)
            u["_page_texts"] = page_texts
            u["printed_page"] = printed_map.get(u["pdf_page"])
        # 断言在净化前（v1 惯例）
        ok, bad = qc_assert(units)
        units = postprocess_units(units)
        for u in units:
            u["doc_id"] = doc["doc_id"]
            u["guideline"] = doc["guideline"]
            u["pdf"] = doc["file"]
            u["profile"] = doc["profile"]
        qc = qc_stats(units, page_texts, figure_pages, toc_pages)
        qc["assert_ok"], qc["assert_fail"] = ok, bad
        qc["pass_rate"] = round(ok / (ok + bad), 4) if ok + bad else 0.0
        all_units_by_doc[doc["doc_id"]] = units
        qc_by_doc[doc["doc_id"]] = qc
        meta_docs.append({
            "doc_id": doc["doc_id"], "guideline": doc["guideline"],
            "file": doc["file"], "profile": doc["profile"],
            "n_pages": n_pages, "n_units": qc["n_units"],
            "figure_pages": figure_pages, "toc_pages": toc_pages,
        })
        print("%s [%s]: pages=%d units=%d graded=%d assert=%s cov=%.3f toc_leak=%d"
              % (doc["doc_id"], doc["profile"], n_pages, qc["n_units"],
                 qc["graded_units"], qc["pass_rate"], qc["coverage"], qc["toc_leak"]),
              flush=True)

    old_stats = {}
    if os.path.exists(OLD_CHUNKS):
        for line in open(OLD_CHUNKS, encoding="utf-8"):
            r = json.loads(line)
            old_stats.setdefault(r["doc_id"], {"n": 0})
            old_stats[r["doc_id"]]["n"] += 1

    total = 0
    with open(os.path.join(OUT_DIR, "chunks_v2.jsonl"), "w", encoding="utf-8") as fp:
        for doc in DOCS:
            for u in all_units_by_doc[doc["doc_id"]]:
                rec = {k: v for k, v in u.items()
                       if not k.startswith("_") and k != "raw_text"}
                fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
                total += 1
    print("total v2 units:", total, flush=True)

    write_report(OUT_DIR, all_units_by_doc, qc_by_doc, old_stats)
    with open(os.path.join(OUT_DIR, "docs_meta_v2.json"), "w", encoding="utf-8") as fp:
        json.dump({
            "built_at": t0.strftime("%Y-%m-%d %H:%M:%S"),
            "chunking": "v2 semantic units (profile-aware), max %d chars sentence-split" % MAX_UNIT_CHARS,
            "note": "parallel to data/docs_gl (golden untouched); no embeddings in this stage",
            "docs": meta_docs,
        }, fp, ensure_ascii=False, indent=2)
    print("DONE", flush=True)


if __name__ == "__main__":
    main()
