"""S5a：Doc-RAG 文档段落路与双路融合（默认关闭）。

设计依据：飞书《S5 设计评审：双路 RAG 与段落级溯源（待拍板）》§2。
定位：在 retrieval_agent 边界为 KG 路并联一路「段落库检索」，两路证据
融合成同一个 List[str] 交给生成层；prompts.py / generate.py 零改动。

三条契约：
  ① 默认关闭：config/intent_routing.yaml 的 doc_retrieval.enabled=false 时
     本模块完全不被加载，/qa 行为与 S4 逐字一致（消融基线保护）。
  ② fail-safe：索引缺失 / 加载失败 / 任何异常 → 降级 KG-only，绝不 500。
  ③ 溯源：融合后的每条依据产出对齐的 traceability 项——Doc 条目带
     chunk_id / source / score，S5b 指南库段落另带 guideline / page / section
     （前端 isCitation 自动渲染「指南名 · 第 X 页 · §章节」蓝字引用）；
     KG 条目标 KG-RAG（S5a 段落库无坐标，仅链路标注）。

融合策略（拍板于 2026-11-15）：每路保底配额 + 统一归一化 rerank。
  - Doc 候选先经同一 reranker 打分并 sigmoid 归一化（与 KG 路同量纲）；
  - 按 doc_min_score / doc_quota_max 圈定入围；
  - 入围 Doc 与 KG 证据合并后统一 rerank 定序，Doc 终选数 ≤ doc_quota_max，
    且有入围时保底 1 条（防止被 KG 压掉，保证溯源实验可测）；
  - 输出沿用既有约定：最高分置于末尾。

S6a 查询改写（2026-11-15，A 提召回第一阶段）：
  口语问题与指南书面语有术语鸿沟（「不适合」vs「禁忌证」、全角 GLP-1RA 等），
  retrieve 前把原问扩展成多路查询变体（原问永远保留，rerank 仍用原问）：
    ① 词典归一：命中口语/缩写模式 → 追加规范术语（TERM_EXPANSIONS）；
    ② 关键词变体：剥离疑问填充词（REWRITE_FILLERS）；
    ③ LLM 改写（rewrite_llm_enabled，qwen2.5 生成贴近指南表述的检索式，
       失败静默降级）。
  各变体独立 embedding+FAISS 召回，按 chunk_id 并集取最高分，再统一 rerank——
  候选是原单路的超集，改写漂移时由原问兜底。配置开关 rewrite_* 见 YAML。
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

import faiss
import numpy as np

from .routing_config import get_doc_retrieval, get_settings

logger = logging.getLogger(__name__)

# bge-large-zh 官方非对称检索用法：查询侧加指令前缀，文档侧不加。
# 实测（2026-11-15）：同一问题下相关段落从 rank 34 → rank 4，召回显著改善；
# 只作用于 Doc 路 FAISS 查询编码，rerank 仍用原始问题，KG 路零影响。
BGE_QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："

DEFAULTS: Dict[str, Any] = {
    "enabled": False,
    "index_path": "data/docs_gl/doc_faiss.index",
    "ids_path": "data/docs_gl/chunk_ids.npy",
    "chunks_path": "data/docs_gl/chunks.jsonl",
    # S6b：候选深度 20→30 / Doc 配额 2→3（缓解融合层丢失；评测验证后定稿）
    "doc_candidate_k": 30,
    "doc_quota_max": 3,
    "doc_min_score": 0.20,
    # S6b 章节词面加成：query↔section 二元词组重叠 × 权重，上限 2×权重
    "section_boost_weight": 0.05,
    # S6a 查询改写：关闭时 retrieve 与 S5 行为逐字一致（消融基线保护）
    "rewrite_enabled": False,
    "rewrite_max_variants": 3,
    "rewrite_llm_enabled": False,
    "rewrite_llm_model": "qwen2.5",
    "rewrite_llm_timeout": 12,
    # P2 索引联动（S7c 落地）：ext 并行索引 + 分组配额 + 软删过滤。
    # ext_enabled = 「文档资料参与问答」总开关（方案 A，2026-11-16）：
    #   false = 纯知识图谱（文档路整体不参与，13 键响应）；
    #   true  = 内置指南(GL)+上传文档(LB) 按 doc_quota_gl/doc_quota_lb 参与，
    #           doc_quota_lb=0 时等价旧「仅内置指南」评测基准口径（跳过 ext 搜索）。
    "ext_enabled": False,
    "ext_index_path": "data/docs_gl_ext/doc_faiss.index",
    "ext_ids_path": "data/docs_gl_ext/chunk_ids.npy",
    "ext_chunks_path": "data/docs_gl_ext/chunks.jsonl",
    "doc_quota_gl": 3,
    "doc_quota_lb": 0,
    "index_auto_refresh": True,
    # S8-P6：参考依据条数——覆盖 per-intent top_k，直接控制答案引用条数（1~10）
    "doc_ref_count": 5,
}

# S6a 词典归一：命中模式（不区分大小写）→ 追加的规范术语/缩写对照。
# 靶子来自 120 题基准「检索未召回」35 题的口语↔术语鸿沟复盘（2026-11-15）。
TERM_EXPANSIONS: List[Tuple[str, str]] = [
    ("TZD", "噻唑烷二酮"),
    ("噻唑烷二酮", "TZD"),
    ("GLP-1", "GLP-1RA 胰高血糖素样肽-1受体激动剂"),
    ("SGLT2", "SGLT2i 钠-葡萄糖共转运蛋白2抑制剂"),
    ("DPP-4", "DPP-4i 二肽基肽酶4抑制剂"),
    ("CCB", "钙通道阻滞剂"),
    ("钙通道阻滞剂", "CCB"),
    ("二氢吡啶", "二氢吡啶类CCB"),
    ("血糖仪", "便携式血糖仪 质控检测"),
    ("校准", "质控检测"),
    ("打胰岛素", "胰岛素注射 胰岛素治疗"),
    ("减重", "体重管理 超重 肥胖"),
    ("减肥", "体重管理 超重 肥胖"),
    ("转诊", "分级诊疗"),
    ("足部", "糖尿病足"),
    ("足浴", "中医适宜技术"),
    ("喝酒", "饮酒 酒精摄入"),
    ("酒精", "饮酒"),
    ("钠敏感", "钠摄入 高钠膳食"),
    ("睡眠不足", "睡眠障碍 睡眠时间"),
    ("有氧运动", "身体活动"),
    ("运动", "身体活动"),
    ("BLI", "行为与生活方式干预"),
    ("行为与生活方式", "BLIs 行为干预"),
    ("CGS", "医患沟通 传播策略"),
    ("CGM", "持续葡萄糖监测"),
    ("持续血糖监测", "持续葡萄糖监测 CGM"),
    ("连续葡萄糖监测", "持续葡萄糖监测 CGM"),
    ("糖化", "糖化血红蛋白 HbA1c"),
    ("酮症酸中毒", "糖尿病酮症酸中毒"),
    ("C肽", "C肽释放试验"),
    ("口服葡萄糖耐量", "OGTT"),
    ("OGTT", "口服葡萄糖耐量试验"),
    ("采血", "采血部位 毛细血管血糖"),
    ("自我管理", "自我管理教育 DSMES"),
    ("技能训练", "技能 自我管理"),
]

# 疑问填充词（按长度降序替换，防子串截胡）；「吗」类尾音词只在句尾剥
REWRITE_FILLERS: List[str] = sorted([
    "什么情况下", "的情况下", "的时候", "什么时候", "怎么办", "怎么样",
    "为什么", "为何", "能不能", "可不可以", "是不是", "要不要", "有没有",
    "请问", "一下", "咋办", "如何", "哪些", "哪个", "什么", "多少", "多久", "怎么",
], key=len, reverse=True)
RE_TRAILING = re.compile(r"[吗呢吧啊呀？?！!]+$")


def effective_settings() -> Dict[str, Any]:
    """YAML 覆盖默认值；缺项 / 非法值由默认表兜底（fail-safe，与 review 同策略）。"""
    cfg = dict(DEFAULTS)
    raw = get_doc_retrieval() or {}
    for k, v in raw.items():
        if v is not None:
            cfg[k] = v
    try:
        cfg["doc_candidate_k"] = max(1, int(cfg["doc_candidate_k"]))
        cfg["doc_quota_max"] = max(0, int(cfg["doc_quota_max"]))
        cfg["doc_min_score"] = float(cfg["doc_min_score"])
        cfg["rewrite_max_variants"] = max(1, int(cfg["rewrite_max_variants"]))
        cfg["section_boost_weight"] = max(0.0, float(cfg["section_boost_weight"]))
        cfg["doc_quota_gl"] = max(0, int(cfg["doc_quota_gl"]))
        cfg["doc_quota_lb"] = max(0, int(cfg["doc_quota_lb"]))
        cfg["doc_ref_count"] = max(1, min(10, int(cfg.get("doc_ref_count") or 5)))
    except (TypeError, ValueError):
        cfg.update({k: DEFAULTS[k] for k in ("doc_candidate_k", "doc_quota_max",
                                             "doc_min_score", "rewrite_max_variants",
                                             "section_boost_weight", "doc_quota_gl",
                                             "doc_quota_lb", "doc_ref_count")})
    cfg["enabled"] = bool(cfg.get("enabled"))
    cfg["rewrite_enabled"] = bool(cfg.get("rewrite_enabled"))
    cfg["rewrite_llm_enabled"] = bool(cfg.get("rewrite_llm_enabled"))
    cfg["ext_enabled"] = bool(cfg.get("ext_enabled"))
    # P3 覆盖层：settings 表（admin 设置面板，DEFAULTS←YAML←settings）。
    # 仅白名单键可被覆盖；空表 = 零影响（现有 YAML 取值不变）。
    # rewrite_*/enabled/seed 类不进覆盖层（锁评测 profile / 消融保护）。
    try:
        from . import governance as gov
        for k, v in gov.get_overrides().items():
            if k in ("ext_enabled", "doc_quota_gl", "doc_quota_lb", "index_auto_refresh", "doc_ref_count"):
                cfg[k] = v
    except Exception:  # noqa: BLE001
        pass
    return cfg


def _llm_rewrite(question: str, cfg: Dict[str, Any]) -> Optional[str]:
    """qwen2.5 生成贴近指南表述的检索式；任何失败返回 None（fail-safe）。"""
    settings = get_settings()
    prompt = (
        "把下面的患者口语问题改写成 2 条贴近临床指南书面表述的检索关键词串，"
        "保留核心医学实体（药名、指标、专有名词），可补充规范术语与缩写全称对照，"
        "不要回答问题。仅输出 JSON：{\"queries\": [\"...\", \"...\"]}\n"
        "问题：" + question
    )
    body = json.dumps({
        "model": cfg.get("rewrite_llm_model") or "qwen2.5",
        "prompt": prompt,
        "format": "json",
        "stream": False,
        "options": {"temperature": 0},
    }, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        settings.get("ollama_url", "http://127.0.0.1:11434/api/generate"),
        data=body, headers={"Content-Type": "application/json"}, method="POST",
    )
    timeout = int(cfg.get("rewrite_llm_timeout") or 12)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        text = json.loads(resp.read().decode("utf-8")).get("response", "")
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    queries = json.loads(m.group(0)).get("queries") or []
    queries = [str(x).strip() for x in queries if str(x).strip()]
    return " ".join(queries[:2]) if queries else None


def _section_bonus(query: str, section: Optional[str], weight: float) -> float:
    """S6b 章节词面加成：query↔section 去停用字一元字重叠 × weight，上限 2×weight。

    零配置纯词面——无需维护章节映射表；对干净标题（如「药物治疗推荐」）
    效果好，对噪音标题（DOI 碎片等）自然趋零。weight=0 时关闭。
    """
    if not section or weight <= 0:
        return 0.0
    STOP = set("的了在是和与及或有对为将从到被把让给以按照通过其中并不也都而但")
    q = {c for c in re.sub(r"[\s\W]+", "", query or "") if c not in STOP}
    s = {c for c in re.sub(r"[\s\W]+", "", section or "") if c not in STOP}
    if len(q) < 2 or len(s) < 2:
        return 0.0
    overlap = len(q & s) / min(len(q), len(s))
    return min(overlap * weight, 2.0 * weight)


def expand_queries(question: str, cfg: Dict[str, Any]) -> List[str]:
    """S6a 查询扩写：原问（必留）→ 词典归一变体 → 关键词变体 → LLM 变体。

    改写只加不减（词典是追加术语而非替换），原问始终占第一路，
    改写漂移时由原问检索兜底；输出按 rewrite_max_variants 截断。
    """
    q = (question or "").strip()
    if not q:
        return []
    if not cfg.get("rewrite_enabled"):
        return [q]
    max_v = int(cfg.get("rewrite_max_variants") or 3)

    extras: List[str] = []
    low = q.lower()
    # 适应/禁忌互斥，避免「不适合」同时命中「适合」的子串规则
    if "不适合" in q:
        extras.append("禁忌证")
    elif "适合" in q:
        extras.append("适应证")
    for pat, exp in TERM_EXPANSIONS:
        if pat.lower() in low:
            for t in exp.split():
                if t not in extras:
                    extras.append(t)

    variants: List[str] = [q]
    if extras:
        variants.append(q + " " + " ".join(extras))
    kw = q
    for f in REWRITE_FILLERS:
        kw = kw.replace(f, " ")
    kw = RE_TRAILING.sub("", kw)
    kw = re.sub(r"\s+", " ", kw).strip()
    if kw and kw != q:
        variants.append(kw + (" " + " ".join(extras) if extras else ""))

    out: List[str] = []
    for v in variants:
        if v not in out:
            out.append(v)

    if cfg.get("rewrite_llm_enabled"):
        try:
            llm_q = _llm_rewrite(q, cfg)
            if llm_q and llm_q not in out:
                out.append(llm_q)
        except Exception as e:  # noqa: BLE001 —— 改写失败不阻断检索
            logger.info("llm rewrite skipped: %s", e)
    return out[:max_v]


def _live_doc_ids() -> Optional[set]:
    """P2 过滤集合：docs.status='active' 且非文本层损坏的 doc_id 白名单
    （软删/硬删/质检门标记统一立即生效——软删 status 变更、硬删整行消失、
    text_damaged=1（S8-P8e 不可清洗乱码）都不在集合里）。
    先增量同步 JSONL 再查，避免新上传尚未入库被误滤。
    任何故障返回 None = 不过滤（fail-safe，GL 基线零影响）。"""
    try:
        from . import library_db as libdb
        libdb.sync_from_jsonl()
        with libdb._db() as conn:
            rows = conn.execute(
                "SELECT doc_id FROM docs WHERE status='active' "
                "AND COALESCE(text_damaged,0)=0").fetchall()
        return {r["doc_id"] for r in rows}
    except Exception:  # noqa: BLE001
        return None


class DocRetriever:
    """段落库检索器：懒加载独立 FAISS + 段落库，进程内单例。

    编码与 rerank 复用 fetcher 注入的 model / tokenizer / reranker，
    不重复加载模型、不额外占用显存。
    """

    _instance: Optional["DocRetriever"] = None
    _lock = threading.Lock()

    @classmethod
    def get(cls) -> "DocRetriever":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def __init__(self):
        self._index = None
        self._order: Optional[np.ndarray] = None
        self._chunks: Dict[str, Dict[str, Any]] = {}
        self._load_error: Optional[str] = None
        self._stamp = None          # GL 三文件 (mtime_ns,size) 戳：变了才重载（P2 热失效）
        self._failed_stamp = None
        self._ext_index = None
        self._ext_order: Optional[np.ndarray] = None
        self._ext_chunks: Dict[str, Dict[str, Any]] = {}
        self._ext_error: Optional[str] = None
        self._ext_stamp = None

    @staticmethod
    def _files_stamp(paths) -> Optional[tuple]:
        out = []
        for p in paths:
            try:
                st = os.stat(p)
                out.append((st.st_mtime_ns, st.st_size))
            except OSError:
                return None
        return tuple(out)

    @staticmethod
    def _load_chunks(path) -> Dict[str, Dict[str, Any]]:
        chunks: Dict[str, Dict[str, Any]] = {}
        with open(path, "r", encoding="utf-8") as fp:
            for line in fp:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                chunks[rec["chunk_id"]] = rec
        return chunks

    def _ensure_loaded(self, base_dir: str) -> bool:
        cfg = effective_settings()
        paths = [os.path.join(base_dir, cfg[k])
                 for k in ("index_path", "ids_path", "chunks_path")]
        stamp = self._files_stamp(paths)
        if self._index is not None:
            if stamp is not None and stamp == self._stamp:
                return True
            # 索引文件被更新（如手动重建）→ 丢弃缓存重载
            self._index = None
            self._load_error = None
        if self._load_error is not None:
            if stamp is not None and stamp == self._failed_stamp:
                return False
            self._load_error = None
        try:
            self._index = faiss.read_index(paths[0])
            self._order = np.load(paths[1])
            self._chunks = self._load_chunks(paths[2])
            self._stamp = stamp
            self._failed_stamp = None
            logger.info("doc index loaded: %d vectors / %d chunks",
                        self._index.ntotal, len(self._chunks))
            return True
        except Exception as e:  # noqa: BLE001 —— Doc 路任何故障都不允许影响 /qa
            self._index = None
            self._load_error = "%s: %s" % (type(e).__name__, e)
            self._failed_stamp = stamp
            logger.warning("doc index load failed (%s); falling back to KG-only", self._load_error)
            return False

    def _ensure_ext_loaded(self, base_dir: str) -> bool:
        """P2：ext 并行索引懒加载 + mtime 失效。缺文件/任何故障 → 只用 GL 路。"""
        cfg = effective_settings()
        paths = [os.path.join(base_dir, cfg[k])
                 for k in ("ext_index_path", "ext_ids_path", "ext_chunks_path")]
        stamp = self._files_stamp(paths)
        if self._ext_index is not None:
            if stamp is not None and stamp == self._ext_stamp:
                return True
            self._ext_index = None
            self._ext_error = None
        if self._ext_error is not None:
            if stamp is not None and stamp == self._ext_stamp:
                return False
            self._ext_error = None
        if stamp is None:
            self._ext_error = "ext index files missing"
            self._ext_stamp = None
            return False
        try:
            self._ext_index = faiss.read_index(paths[0])
            self._ext_order = np.load(paths[1])
            self._ext_chunks = self._load_chunks(paths[2])
            self._ext_stamp = stamp
            logger.info("ext index loaded: %d vectors / %d chunks",
                        self._ext_index.ntotal, len(self._ext_chunks))
            return True
        except Exception as e:  # noqa: BLE001
            self._ext_index = None
            self._ext_error = "%s: %s" % (type(e).__name__, e)
            self._ext_stamp = stamp
            logger.warning("ext index load failed (%s); GL-only", self._ext_error)
            return False

    def retrieve(self, query_text: str, model, tokenizer, reranker, base_dir: str,
                 top_m: Optional[int] = None) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """Doc 段落召回：FAISS 余弦召回 → 同一 reranker 归一化打分。

        返回 (items, meta)；items 按 rerank 分数降序，每项
        {text, score, chunk_id, source, guideline, page, section}。
        异常时 ([], {error: ...})。
        """
        cfg = effective_settings()
        meta: Dict[str, Any] = {"enabled": True}
        try:
            if not self._ensure_loaded(base_dir):
                return [], {"enabled": True, "error": self._load_error or "index unavailable"}
            m = int(top_m or cfg["doc_candidate_k"])
            m = max(1, min(m, int(self._index.ntotal)))
            from .Embedding import encode_text  # 与 KG 路同一编码器语义

            # P2：ext 并行索引（LB 命名空间）。缺文件/故障 → 降级 GL-only（fail-safe）。
            # 方案 A：quota_lb=0 = 上传文档不进证据 → 跳过 ext 加载与搜索，
            # 候选集纯 GL（即旧「仅内置指南」评测基准口径）。
            ext_on = bool(cfg.get("ext_enabled"))
            lb_wanted = int(cfg.get("doc_quota_lb") or 0) > 0
            ext_ready = ext_on and lb_wanted and self._ensure_ext_loaded(base_dir)
            if ext_on:
                meta["ext"] = {
                    "loaded": ext_ready,
                    "skipped": None if lb_wanted else "quota_lb=0",
                    "error": None if not lb_wanted else (None if ext_ready else self._ext_error),
                }

            # S6a：多变体各自召回 → chunk_id 并集取最高分；rerank 仍用原问
            variants = expand_queries(query_text, cfg)
            meta["n_query_variants"] = len(variants)
            best: Dict[str, Tuple[float, Dict[str, Any]]] = {}
            for v in variants:
                q = np.asarray(encode_text(model, tokenizer, BGE_QUERY_PREFIX + v),
                               dtype=np.float32)
                faiss.normalize_L2(q)
                D, I = self._index.search(q, k=m)
                for row, score in zip(I[0], D[0]):
                    if row < 0:
                        continue
                    cid = str(self._order[row])
                    rec = self._chunks.get(cid)
                    if not rec:
                        continue
                    fs = float(score)
                    if cid not in best or fs > best[cid][0]:
                        best[cid] = (fs, rec)
                if ext_ready:
                    me = max(1, min(m, int(self._ext_index.ntotal)))
                    D, I = self._ext_index.search(q, k=me)
                    for row, score in zip(I[0], D[0]):
                        if row < 0:
                            continue
                        cid = str(self._ext_order[row])
                        rec = self._ext_chunks.get(cid)
                        if not rec:
                            continue
                        fs = float(score)
                        if cid not in best or fs > best[cid][0]:
                            best[cid] = (fs, rec)
            # P2 删除过滤：LB 段 doc 须在库内 active（软删/硬删立即生效）；
            # GL 命名空间不受库管恒放行。live=None（库故障）= 不过滤。
            live = _live_doc_ids()
            if live is not None:
                best = {cid: v for cid, v in best.items()
                        if not _is_lb(v[1]) or v[1].get("doc_id") in live}
            ordered = sorted(best.items(), key=lambda kv: kv[1][0], reverse=True)
            cap = m * max(1, len(variants))   # rerank 深度随变体数放宽
            cand_ids = [cid for cid, _ in ordered[:cap]]
            cand_texts = [rec["text"] for _, (_, rec) in ordered[:cap]]
            meta["n_candidates"] = len(cand_texts)
            if not cand_texts:
                meta["n_scored"] = 0
                return [], meta
            scored = reranker.rerank(query_text, cand_texts, len(cand_texts))
            items = []
            by_text = {t: cid for t, cid in zip(cand_texts, cand_ids)}
            sec_w = cfg.get("section_boost_weight", 0.0)
            for text, logit in scored:
                s = max(-30.0, min(30.0, float(logit)))
                rec = self._chunks.get(by_text.get(text, ""), {}) \
                    or self._ext_chunks.get(by_text.get(text, ""), {})
                base_score = 1.0 / (1.0 + math.exp(-s))
                # S6b：章节词面加成（query↔section 二元词组重叠）
                bonus = _section_bonus(query_text, rec.get("section"), sec_w)
                item = {
                    "text": text,
                    "score": min(1.0, base_score + bonus),
                    "chunk_id": by_text.get(text, ""),
                    "source": rec.get("source", "knowledge.json"),
                    # S5b：原文坐标随段落透传；S5a 段落库无这些字段时为 None
                    "guideline": rec.get("guideline"),
                    "page": rec.get("pdf_page"),
                    "section": rec.get("section"),
                    # S5d：PDF 文件名（data/guidelines/ 下），前端拼跳转链接用
                    "pdf": rec.get("pdf"),
                }
                # P2：pdf_base 仅 ext 开启时透传（关态 traceability 逐字节不变）
                if ext_on:
                    item["pdf_base"] = rec.get("pdf_base") or "/qa/guidelines/"
                items.append(item)
            meta["n_scored"] = len(items)
            meta["score_max"] = round(items[0]["score"], 3) if items else None
            meta["score_min"] = round(items[-1]["score"], 3) if items else None
            return items, meta
        except Exception as e:  # noqa: BLE001
            logger.warning("doc retrieve failed: %s", e)
            return [], {"enabled": True, "error": "%s: %s" % (type(e).__name__, e)}


def _doc_trace(d: Dict[str, Any]) -> Dict[str, Any]:
    """Doc 证据溯源项：基础坐标 + S5b 原文坐标（guideline/page/section）。

    前端 sourceText/isCitation 识别 guideline 或 page 非空即走
    「指南名 · 第 X 页 · §章节」蓝字引用；S5a 段落库无坐标时不带这两键。
    """
    t: Dict[str, Any] = {
        "doc": d.get("chunk_id"),
        "source": d.get("source"),
        "score": round(float(d.get("score") or 0.0), 3),
    }
    if d.get("guideline"):
        t["guideline"] = d["guideline"]
        if d.get("page") is not None:
            t["page"] = d["page"]
        if d.get("section"):
            t["section"] = d["section"]
        # S5d：点击跳转用；老索引无 pdf 字段时按「指南名.pdf」兜底
        # （data/guidelines/ 六篇文件名与 guideline 展示名一一对应）
        t["pdf"] = d.get("pdf") or (str(d["guideline"]) + ".pdf")
        # P2：pdf_base 透传（GL=/qa/guidelines/，LB=/qa/library/pdfs/）；
        # ext 关态 items 不带此键 → traceability 逐字节与 S6b 一致
        if d.get("pdf_base"):
            t["pdf_base"] = d["pdf_base"]
    return t


def _is_lb(d: Dict[str, Any]) -> bool:
    """P2 分组配额：LB 命名空间（外源文档库）段落判定。"""
    return str(d.get("chunk_id") or "").startswith("LB")


def fuse_kg_doc(query_text: str, kg_texts: List[str], doc_items: List[Dict[str, Any]],
                reranker, top_k: int, quota_max: int, min_score: float,
                quota_gl: Optional[int] = None, quota_lb: int = 0,
                ) -> Tuple[List[str], List[Dict[str, Any]], Dict[str, Any]]:
    """配额 + 统一归一化 rerank 融合。

    P2 分组配额（quota_gl 非 None 时启用）：GL 段保底 quota_gl、LB 段独立
    quota_lb（0=不进最终证据），LB 不挤占 GL 配额——ext off 或 quota_lb=0
    时输出与 S6b 逐字一致（基准保护）。

    返回 (final_texts, traceability, stats)：
      - final_texts 与 S4 约定一致：最高分置于末尾；
      - traceability 与 final_texts 等长：Doc 项经 _doc_trace（S5b 带
        guideline/page/section），KG 项 {source: KG-RAG, score}。
    """
    top_k = max(1, int(top_k))
    quota_max = max(0, int(quota_max))
    grouped = quota_gl is not None
    if grouped:
        quota_gl = max(0, int(quota_gl))
        quota_lb = max(0, int(quota_lb))
        gl_ok = [d for d in doc_items
                 if not _is_lb(d) and float(d.get("score") or 0.0) >= float(min_score)][:quota_gl]
        lb_ok = [d for d in doc_items
                 if _is_lb(d) and float(d.get("score") or 0.0) >= float(min_score)][:quota_lb]
        doc_picks = gl_ok + lb_ok
    else:
        doc_picks = [d for d in doc_items if float(d.get("score") or 0.0) >= float(min_score)][:quota_max]
    stats: Dict[str, Any] = {
        "n_doc_picks": len(doc_picks),
        "n_doc_in_final": 0,
        "doc_chunk_ids": [d["chunk_id"] for d in doc_picks],
    }

    if not doc_picks:
        trace = [{"source": "KG-RAG"} for _ in kg_texts]
        return list(kg_texts), trace, stats

    if not kg_texts:
        picked = list(doc_picks[:top_k])
        picked.sort(key=lambda x: x["score"])          # 最高分置于末尾
        trace = [_doc_trace(d) for d in picked]
        stats["n_doc_in_final"] = len(picked)
        return [d["text"] for d in picked], trace, stats

    # 统一 rerank：KG 证据 + 入围 Doc 合并后同量纲定序
    union = list(kg_texts) + [d["text"] for d in doc_picks]
    doc_by_text = {d["text"]: d for d in doc_picks}
    scored = reranker.rerank(query_text, union, len(union))
    annotated: List[Dict[str, Any]] = []
    for text, logit in scored:
        s = max(-30.0, min(30.0, float(logit)))
        s = 1.0 / (1.0 + math.exp(-s))
        if text in doc_by_text:
            d = doc_by_text[text]
            annotated.append({"text": text, "score": s, "path": "doc",
                              "chunk_id": d["chunk_id"], "source": d["source"],
                              "guideline": d.get("guideline"), "page": d.get("page"),
                              "section": d.get("section"), "pdf": d.get("pdf"),
                              "pdf_base": d.get("pdf_base")})
        else:
            annotated.append({"text": text, "score": s, "path": "kg"})

    annotated.sort(key=lambda x: x["score"], reverse=True)   # 降序挑选
    selected: List[Dict[str, Any]] = []
    n_doc = 0
    n_gl = 0
    n_lb = 0
    for a in annotated:
        if a["path"] == "doc":
            if grouped:
                # P2 分组终选：GL/LB 各自计数，LB 不挤占 GL 配额
                if _is_lb(a):
                    if n_lb >= quota_lb:
                        continue
                    n_lb += 1
                else:
                    if n_gl >= quota_gl:
                        continue
                    n_gl += 1
            else:
                if n_doc >= quota_max:
                    continue
            n_doc += 1
        selected.append(a)
        if len(selected) >= top_k:
            break
    # 保底：有入围 Doc 却被 KG 全压掉时，替换最低分 KG，保证溯源实验可测
    if n_doc == 0:
        best_doc = next((a for a in annotated if a["path"] == "doc"), None)
        if best_doc is not None:
            for i, a in enumerate(selected):
                if a["path"] == "kg":
                    selected.pop(i)
                    selected.append(best_doc)
                    n_doc = 1
                    break

    selected.sort(key=lambda x: x["score"])                   # 最高分置于末尾
    trace: List[Dict[str, Any]] = []
    for a in selected:
        if a["path"] == "doc":
            trace.append(_doc_trace(a))
        else:
            trace.append({"source": "KG-RAG", "score": round(a["score"], 3)})
    stats["n_doc_in_final"] = n_doc
    stats["score_floor"] = round(selected[0]["score"], 3) if selected else None
    stats["score_ceiling"] = round(selected[-1]["score"], 3) if selected else None
    return [a["text"] for a in selected], trace, stats
