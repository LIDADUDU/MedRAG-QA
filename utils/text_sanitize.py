# -*- coding: utf-8 -*-
"""文本层乱码治理：私用区/异体字游程剔除 + 文本层损伤评估。

供 scripts/chunk_v2.py（v2 分块）与 scripts/library_ingest.py（上传入库）共用——
正则单一来源，避免多处漂移。全部用 \\uXXXX 显式转义（纯 ASCII 正则体，
杜绝字面生僻字符在传输中损坏的老坑）。

设计边界：
  * 只治「字形映射缺失」类乱码（ToUnicode 缺失 → PUA 方框 / 异体字游程 /
    ASCII 字形码汤），不做 OCR、不猜原文——文本层丢掉的信息无法还原；
  * 希腊字母刻意放行（β/χ²/μg 等医学文本合法用字）；
  * GL 基准（data/docs_gl/）不使用本模块——切段口径与 976 段金标准一字节不能改；
  * 质检评估必须在剔除之前做（剔除会销毁损伤信号）。
"""
import re

# ---- 私用区：ToUnicode 缺失时字形码落到 PUA，渲染成方框 □ / 􀤕 ----
RE_PUA = re.compile(
    "[\uE000-\uF8FF\uFEFF\uFFFD\u00AD"
    "\U000F0000-\U000FFFFD\U00100000-\U0010FFFD]"
)

# ---- 异体字：中文临床指南绝不应出现的文字块（希腊字母刻意排除） ----
_ILL_CLASS = (
    "[\u0370-\u037F]"   # 古希腊符号/科普特寄居（希腊字母区左侧）
    "|[\u03E2-\u03FF]"  # 科普特寄居（希腊字母区右侧，如 Ϥ）
    "|[\u0400-\u052F]"  # 西里尔（含补充）
    "|[\u0530-\u058F]"  # 亚美尼亚
    "|[\u0590-\u05FF]"  # 希伯来
    "|[\u0600-\u06FF]"  # 阿拉伯
    "|[\u0700-\u07FF]"  # 叙利亚/塔安那/NKo
    "|[\u0800-\u08FF]"  # 撒玛利亚/曼达/阿拉伯扩展
    "|[\u0900-\u0DFF]"  # 印度系（天城~僧伽罗）
    "|[\u0E00-\u0EFF]"  # 泰文/老挝
    "|[\u0F00-\u0FFF]"  # 藏文
    "|[\u1000-\u109F]"  # 缅文
    "|[\u10A0-\u10FF]"  # 格鲁吉亚
    "|[\u1100-\u11FF]"  # 谚文（字母）
    "|[\u1200-\u139F]"  # 埃塞俄比亚
    "|[\u13A0-\u13FF]"  # 切罗基
    "|[\u16A0-\u16FF]"  # 卢恩文
    "|[\u1700-\u17FF]"  # 东南亚字母（他加禄~高棉）
    "|[\u2C00-\u2C5F]"  # 格拉哥里字母
    "|[\u2C80-\u2CFF]"  # 科普特字母
    "|[\u2D00-\u2D2F]"  # 格鲁吉亚补充
    "|[\u3130-\u318F]"  # 谚文（兼容字母）
    "|[\uAC00-\uD7AF]"  # 谚文（音节）
    "|[\uFB1D-\uFB4F]"  # 希伯来表现形式
    "|[\uFB50-\uFDFF]"  # 阿拉伯表现形式A
    "|[\uFE70-\uFEFF]"  # 阿拉伯表现形式B
)
RE_ILL_CHARS = re.compile("(?:" + _ILL_CLASS + ")")   # 单字符（损伤计数用）
RE_ILL = re.compile("(?:" + _ILL_CLASS + ")+")        # 游程（剔除用）

# ---- ASCII 字形码汤判定（英文合法文本以多字母词为主，乱码汤以单字母+数字符号为主） ----
_RE_WORD3 = re.compile(r"[A-Za-z]{3,}")
_RE_PUNCT_ASCII = re.compile(r"[\x21-\x2f\x3a-\x40\x5b-\x60\x7b-\x7e]")

# 质检阈值（据 2026-11-17 全库扫描调参：TB 依从性指南 47 段 19 段全乱码须命中，
# GL 镜像偶发 PUA 方框段、纯数字表格行、英文参考文献段须放行）
MIN_JUDGE_CHARS = 24        # 过短文本不判（页码行/标题行/表头）
MIN_JUDGE_LETTERS = 8       # 字母过少不判 ASCII 汤（纯数字/符号行放行）
ILL_RATIO_BAD = 0.04        # 异体字+PUA 字符占比 > 4% 即判损伤
CJK_LOW = 0.12              # 非中文文本才做英文词形检查
WORD3_RATIO_BAD = 0.55      # 3+ 字母词占字母比 < 55% 判 ASCII 汤
SOUP_RATIO_BAD = 0.30       # 标点+数字占比 > 30% 且词形差 → 汤
DOC_DAMAGED_RATIO = 0.15    # 文档级：不可清洗损伤字符占比 ≥ 15% 判文本层损坏
GUTTED_RATIO = 0.20         # 或：全文清洗后剩余非空字符 < 20%（整篇被噪声掏空）


def strip_garble(s):
    """剔除私用区与异体字游程。幂等；不动希腊/拉丁/中文/数字。"""
    if not s:
        return s
    s = RE_PUA.sub("", s)
    s = RE_ILL.sub("", s)
    return s


def text_damage(t):
    """单段文本层损伤判定。返回 (is_damaged, reasons)。只看字形统计，不做内容判断。"""
    s = (t or "").strip()
    if not s:
        return False, set()
    nonsp = [c for c in s if not c.isspace()]
    n = len(nonsp) or 1
    ill = sum(1 for c in nonsp if RE_ILL_CHARS.match(c)) + sum(
        1 for c in nonsp if RE_PUA.match(c))
    cjk = sum(1 for c in nonsp if "一" <= c <= "鿿")
    letters = sum(1 for c in nonsp if c.isascii() and c.isalpha())
    digits = sum(1 for c in nonsp if c.isdigit())
    punct = sum(1 for c in nonsp if _RE_PUNCT_ASCII.match(c))

    reasons = set()
    # 异体字/PUA：任何长度都判（此类字符在中文医学文本里不该出现）；
    # n>=4 防单字符噪声误伤
    if n >= 4 and ill / n > ILL_RATIO_BAD:
        reasons.add("ill_script")
    # ASCII 汤：需要长度与字母量门槛（短英文片段/纯数字行放行）
    if len(s) >= MIN_JUDGE_CHARS and cjk / n < CJK_LOW \
            and len(s) >= 60 and letters >= MIN_JUDGE_LETTERS:
        words3 = sum(len(w) for w in _RE_WORD3.findall(s))
        word_r = words3 / max(1, letters)
        soup_r = (punct + digits) / n
        if word_r < WORD3_RATIO_BAD or (soup_r > SOUP_RATIO_BAD and word_r < 0.75):
            reasons.add("ascii_soup")
    return bool(reasons), reasons


def seg_verdict(raw):
    """单段最终损伤判定：区分「可清洗」与「不可清洗」。

    * ascii_soup（字形码汤/错码页）：信息在提取时已丢，清洗救不了 → 损伤；
    * ill_script（PUA 方框/异体字游程）：strip_garble 可救 → **不判损伤**，
      清洗后剩下的就是正文。
    返回 (is_damaged, reasons)。
    """
    bad, why = text_damage(raw)
    if not bad:
        return False, set()
    if "ascii_soup" in why:
        return True, why
    return False, set()


def assess_texts(texts):
    """按字符加权聚合一批文本的损伤占比，给出文档级判定。

    判损坏（text_damaged=1）当且仅当：
      ① 不可清洗损伤（ascii_soup）字符占比 ≥ DOC_DAMAGED_RATIO；或
      ② 全文清洗后剩余非空字符 < 原始的 GUTTED_RATIO（整篇被噪声掏空）。
    必须喂**剔除前**的原始文本——剔除会销毁 ill_script 损伤信号。
    """
    total = damaged = n_damaged = 0
    kept = 0
    reasons = set()
    n_texts = 0
    for t in texts:
        s = t or ""
        if not s.strip():
            continue
        n_texts += 1
        bad, why = seg_verdict(s)
        weight = len([c for c in s if not c.isspace()])
        total += weight
        kept += len([c for c in strip_garble(s) if not c.isspace()])
        if bad:
            damaged += weight
            n_damaged += 1
            reasons |= why
    ratio = (damaged / total) if total else 0.0
    kept_ratio = (kept / total) if total else 1.0
    gutted = total > 0 and kept_ratio < GUTTED_RATIO
    return {
        "text_damaged": 1 if (ratio >= DOC_DAMAGED_RATIO or gutted) else 0,
        "damaged_ratio": round(ratio, 4),
        "kept_ratio": round(kept_ratio, 4),
        "gutted": gutted,
        "n_texts": n_texts,
        "n_damaged": n_damaged,
        "reasons": sorted(reasons),
    }
