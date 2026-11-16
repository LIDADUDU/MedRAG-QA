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
from .routing_config import get_doc_retrieval


def _evidence_brief(evidences: List[str]) -> str:
    return " | ".join(
        (k.strip().splitlines() or [""])[0][:32] for k in evidences
    ) or "（无命中依据）"


def _doc_fusion(state: QAState, fetcher: Any, meta: Dict[str, Any]) -> None:
    """S5a：Doc 段落路召回 + 配额/归一化 rerank 融合。

    方案 A（2026-11-16）：ext_enabled=false 时文档路整体不参与——纯知识图谱，
    traceability 保持 None（13 键响应）；true 时内置指南(GL)+上传文档(LB) 按
    分组配额参与（doc_quota_lb=0 → 仅 GL）。
    任何异常降级 KG-only 并写入 meta['doc']['error']，绝不影响 /qa 主链路。
    成功时覆盖 state.evidences / state.traceability，并把统计并进 meta['doc']。
    """
    from .doc_retrieval import DocRetriever, effective_settings, fuse_kg_doc

    cfg = effective_settings()
    if not cfg.get("ext_enabled"):
        # 方案 A：外源资料开关关闭 = 纯知识图谱，文档路不参与（13 键响应）。
        # 显式写一步轨迹，让开关效果在思考过程里可见。
        meta["doc"] = {"enabled": False, "skipped": "ext_disabled"}
        state.step("③ 检索（Doc 路）：外源资料开关关闭，本次仅知识图谱作答。")
        return  # 方案 A：外源资料开关关闭 = 纯知识图谱，文档路不参与
    top_k = int(meta.get("top_k") or 3)
    try:
        t0 = time.time()
        doc_items, dmeta = DocRetriever.get().retrieve(
            state.question, fetcher.model, fetcher.tokenizer, fetcher.reranker,
            fetcher.base_dir, top_m=cfg["doc_candidate_k"],
        )
        # P2 分组配额：GL 保底 / LB 独立，LB 不挤占 GL 配额（方案 A 后恒生效，
        # 修复旧「GL 配额仅 ext 开时生效」问题——现文档路必走分组融合）
        fuse_kw = dict(
            top_k=top_k, quota_max=cfg["doc_quota_max"], min_score=cfg["doc_min_score"],
            quota_gl=cfg["doc_quota_gl"], quota_lb=cfg["doc_quota_lb"],
        )
        texts, trace, fmeta = fuse_kg_doc(
            state.question, list(state.evidences), doc_items, fetcher.reranker,
            **fuse_kw,
        )
        state.evidences = texts
        state.traceability = trace
        dmeta.update(fmeta)
        dmeta["fusion_s"] = round(time.time() - t0, 2)
        meta["doc"] = dmeta
        if fmeta.get("n_doc_in_final", 0) or dmeta.get("n_candidates"):
            state.step(
                f"③ 检索（Doc 路）：段落候选 {dmeta.get('n_candidates', 0)} 条 → "
                f"配额入围 {fmeta.get('n_doc_picks', 0)} 条 → 终选 "
                f"{fmeta.get('n_doc_in_final', 0)} 条"
                f"（chunk: {', '.join(fmeta.get('doc_chunk_ids') or []) or '—'}）。"
            )
    except Exception as e:  # noqa: BLE001 —— Doc 路故障必须降级为 KG-only
        meta["doc"] = {"enabled": True, "error": "%s: %s" % (type(e).__name__, e)}
        state.traceability = [{"source": "KG-RAG"} for _ in state.evidences]


def retrieval_agent(state: QAState, fetcher: Any) -> QAState:
    """② 检索执行器：按 RetrievalPlan 调 KG-RAG 工具，写入 evidences / 轨迹。

    S5a：doc_retrieval.enabled=true 时并联 Doc 段落路并融合；默认 false，
    本函数行为与 S4 逐字一致（含 reasoning 文本），保证消融基线可比。
    """
    t0 = time.time()
    evidences, meta = fetcher.retrieve(state.question, state.plan)
    state.evidences = evidences
    state.retrieval_s = time.time() - t0
    meta["retrieval_s"] = round(state.retrieval_s, 2)

    doc_cfg = get_doc_retrieval()
    if (doc_cfg.get("enabled") and state.plan is not None
            and getattr(state.plan, "focus", "none") != "none"):
        _doc_fusion(state, fetcher, meta)
    state.retrieval_meta = meta

    thr = meta.get("rerank_threshold")
    state.step(
        f"③ 检索：方向={state.intent_label or state.intent}"
        f"（focus={meta['focus']}，top_k={meta['top_k']}），"
        f"FAISS 候选 {meta['n_candidates']} 条 → 图扩展="
        f"{'开' if meta['expand_graph'] else '关'} → rerank"
        f"（阈值 {thr if thr is not None else '关闭'}"
        f"{'，阈值不足已回退' if meta.get('threshold_relaxed') else ''}），"
        f"命中 {len(state.evidences)} 条依据：{_evidence_brief(state.evidences)}；"
    )
    return state
