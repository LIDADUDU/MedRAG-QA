"""RetrievalAgent（S2）：意图驱动的检索执行器。

评审稿 §4：② RetrievalAgent 按 plan 调工具：KG-RAG / Doc-RAG(阶段 C) / 短路。
本阶段只接 KG-RAG 一路；工具层实现在 utils/generate.py::MedicalKnowledgeFetcher.retrieve()，
本文件负责「读 QAState.plan → 调工具 → 写回 QAState」这一 Agent 边界，
保持 fn(state) -> state 的纯函数范式（fetcher 作为工具依赖注入）。

S1 时检索路径对所有意图相同（FAISS k=30 固定 → 全量图扩展 → rerank top_k），
plan 里只有 top_k 生效。S2 让 focus / candidate_k / expand_graph /
rerank_threshold 四个维度全部真实作用于检索，并把实际生效值写进
state.retrieval_meta 落盘，便于 S6 消融与调参。
"""
import time
from typing import Any, Dict, List

from .qa_state import QAState


def _evidence_brief(evidences: List[str]) -> str:
    return " | ".join(
        (k.strip().splitlines() or [""])[0][:32] for k in evidences
    ) or "（无命中依据）"


def retrieval_agent(state: QAState, fetcher: Any) -> QAState:
    """② 检索执行器：按 RetrievalPlan 调 KG-RAG 工具，写入 evidences / 轨迹。"""
    t0 = time.time()
    evidences, meta = fetcher.retrieve(state.question, state.plan)
    state.evidences = evidences
    state.retrieval_s = time.time() - t0
    meta["retrieval_s"] = round(state.retrieval_s, 2)
    state.retrieval_meta = meta

    thr = meta.get("rerank_threshold")
    state.step(
        f"③ 检索：方向={state.intent_label or state.intent}"
        f"（focus={meta['focus']}，top_k={meta['top_k']}），"
        f"FAISS 候选 {meta['n_candidates']} 条 → 图扩展="
        f"{'开' if meta['expand_graph'] else '关'} → rerank"
        f"（阈值 {thr if thr is not None else '关闭'}"
        f"{'，阈值不足已回退' if meta.get('threshold_relaxed') else ''}），"
        f"命中 {len(evidences)} 条依据：{_evidence_brief(evidences)}；"
    )
    return state
