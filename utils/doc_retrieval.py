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
"""
from __future__ import annotations

import json
import logging
import math
import os
import threading
from typing import Any, Dict, List, Optional, Tuple

import faiss
import numpy as np

from .routing_config import get_doc_retrieval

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
    "doc_candidate_k": 20,
    "doc_quota_max": 2,
    "doc_min_score": 0.20,
}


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
    except (TypeError, ValueError):
        cfg.update({k: DEFAULTS[k] for k in ("doc_candidate_k", "doc_quota_max", "doc_min_score")})
    cfg["enabled"] = bool(cfg.get("enabled"))
    return cfg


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

    def _ensure_loaded(self, base_dir: str) -> bool:
        if self._index is not None:
            return True
        if self._load_error is not None:
            return False
        try:
            cfg = effective_settings()
            idx = os.path.join(base_dir, cfg["index_path"])
            ids = os.path.join(base_dir, cfg["ids_path"])
            chunks_path = os.path.join(base_dir, cfg["chunks_path"])
            self._index = faiss.read_index(idx)
            self._order = np.load(ids)
            chunks: Dict[str, Dict[str, Any]] = {}
            with open(chunks_path, "r", encoding="utf-8") as fp:
                for line in fp:
                    line = line.strip()
                    if not line:
                        continue
                    rec = json.loads(line)
                    chunks[rec["chunk_id"]] = rec
            self._chunks = chunks
            logger.info("doc index loaded: %d vectors / %d chunks", self._index.ntotal, len(chunks))
            return True
        except Exception as e:  # noqa: BLE001 —— Doc 路任何故障都不允许影响 /qa
            self._load_error = "%s: %s" % (type(e).__name__, e)
            logger.warning("doc index load failed (%s); falling back to KG-only", self._load_error)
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

            q = np.asarray(encode_text(model, tokenizer, BGE_QUERY_PREFIX + query_text),
                           dtype=np.float32)
            faiss.normalize_L2(q)
            D, I = self._index.search(q, k=m)
            cand_ids, cand_texts = [], []
            for row, score in zip(I[0], D[0]):
                if row < 0:
                    continue
                cid = str(self._order[row])
                rec = self._chunks.get(cid)
                if not rec:
                    continue
                cand_ids.append(cid)
                cand_texts.append(rec["text"])
            meta["n_candidates"] = len(cand_texts)
            if not cand_texts:
                meta["n_scored"] = 0
                return [], meta
            scored = reranker.rerank(query_text, cand_texts, len(cand_texts))
            items = []
            by_text = {t: cid for t, cid in zip(cand_texts, cand_ids)}
            for text, logit in scored:
                s = max(-30.0, min(30.0, float(logit)))
                rec = self._chunks.get(by_text.get(text, ""), {})
                items.append({
                    "text": text,
                    "score": 1.0 / (1.0 + math.exp(-s)),
                    "chunk_id": by_text.get(text, ""),
                    "source": rec.get("source", "knowledge.json"),
                    # S5b：原文坐标随段落透传；S5a 段落库无这些字段时为 None
                    "guideline": rec.get("guideline"),
                    "page": rec.get("pdf_page"),
                    "section": rec.get("section"),
                    # S5d：PDF 文件名（data/guidelines/ 下），前端拼跳转链接用
                    "pdf": rec.get("pdf"),
                })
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
    return t


def fuse_kg_doc(query_text: str, kg_texts: List[str], doc_items: List[Dict[str, Any]],
                reranker, top_k: int, quota_max: int, min_score: float,
                ) -> Tuple[List[str], List[Dict[str, Any]], Dict[str, Any]]:
    """配额 + 统一归一化 rerank 融合。

    返回 (final_texts, traceability, stats)：
      - final_texts 与 S4 约定一致：最高分置于末尾；
      - traceability 与 final_texts 等长：Doc 项经 _doc_trace（S5b 带
        guideline/page/section），KG 项 {source: KG-RAG, score}。
    """
    top_k = max(1, int(top_k))
    quota_max = max(0, int(quota_max))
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
                              "section": d.get("section"), "pdf": d.get("pdf")})
        else:
            annotated.append({"text": text, "score": s, "path": "kg"})

    annotated.sort(key=lambda x: x["score"], reverse=True)   # 降序挑选
    selected: List[Dict[str, Any]] = []
    n_doc = 0
    for a in annotated:
        if a["path"] == "doc":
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
