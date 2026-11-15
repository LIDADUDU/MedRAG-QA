"""ComposerAgent（S3）：结构化 CoT 组织器。

评审稿 §4 ③：语言组织节点「证据 → 推论 → 结论（按 profile 组织语言）」；
评审稿 §5 S3 验收：推理链可展示、可落盘、可回放。

设计取舍（关系到消融实验，勿轻易改动）：
    本 Agent **不调用大模型、不修改 system prompt、不改写 state.final**。
    三段链的每一项都来自 QAState 已经落盘的真实数据：
        证据 ← state.evidences（RetrievalAgent 实际返回，逐条摘要）
        推论 ← 由检索统计 / 意图 / PromptProfile 派生的「推断约束说明」，可审计
        结论 ← state.final（生成执行器原始输出，逐字不变）
    因此 P1 / S1 / S2 / S2.5 的回答文本仍可与 S3 逐字对比；S4 ReviewAgent
    可直接基于本结构做事实核查（结论是否由证据支撑）。

「推论」不是让模型自由生成一段思考，而是显式写出「从证据到结论」所受的
约束与依据范围 —— 与 1030 组会「思维链要保留」的原意一致：可落盘、可回放、
可评测，而不是不可核验的隐藏推理。
"""
from typing import Any, Dict

from .qa_state import QAState

CHAIN_VERSION = 1


def _evidence_brief(text: str, limit: int = 120) -> str:
    """证据摘要：避免把整段图谱渲染文本塞进 HTTP 响应与日志。"""
    raw = (text or "").strip()
    if not raw:
        return "（空依据）"
    if len(raw) <= limit:
        return raw.replace("\n", " ")
    first = (raw.splitlines() or [""])[0].strip()[:limit]
    return f"{first} …（共 {len(raw)} 字）"


def _profile_view(state: QAState) -> Dict[str, Any]:
    """S3 消费 S2.5 落到 profile / prompt_profile 的回复骨架、风险等级与免责标志。"""
    p = state.profile
    pp = state.prompt_profile or {}
    skeleton = getattr(p, "answer_skeleton", None) or pp.get("skeleton") or "按依据组织"
    risk_level = getattr(p, "risk_level", None) or pp.get("risk_level") or "low"
    disclaimer = getattr(p, "disclaimer", None)
    if disclaimer is None:
        disclaimer = bool(pp.get("disclaimer", False))
    return {
        "reply_style": skeleton,
        "risk_level": risk_level,
        "disclaimer": bool(disclaimer),
        "user_level": state.user_level,
    }


def _inference(state: QAState, view: Dict[str, Any]) -> str:
    """推论：说明证据如何被约束成结论，不产生新的医学判断。"""
    if state.short_circuit:
        return (
            f"意图判定为「{state.intent_label or state.intent}」，命中非医学 / 超范围短路规则；"
            "未触发知识检索与大模型生成，结论仅为固定拒答文案，不含医学推断。"
        )
    meta = state.retrieval_meta or {}
    n = len(state.evidences)
    parts = [
        f"检索方向={meta.get('focus', 'entity')}，"
        f"FAISS 候选 {meta.get('n_candidates', 0)} 条 → 保留 {n} 条依据"
    ]
    thr = meta.get("rerank_threshold")
    if thr is not None:
        tail = "（分数不足已回退）" if meta.get("threshold_relaxed") else ""
        score = meta.get("score_max")
        tail += f"，最高归一化分 {score}" if score is not None else ""
        parts.append(f"rerank 阈值 {thr}{tail}")
    parts.append(f"按「{view['reply_style']}」骨架与 {view['user_level']} 受众组织语言")
    if n == 0:
        parts.append("无可用依据，结论应声明「根据现有知识无法回答」")
    else:
        parts.append(f"结论仅在上述 {n} 条依据范围内成立，不引入外部知识")
    if view["risk_level"] in ("high", "medium"):
        parts.append(f"风险等级 {view['risk_level']}")
    if view["disclaimer"]:
        parts.append("需保留免责 / 遵医嘱提示（S4 审核时校验）")
    return "；".join(parts) + "。"


def composer_agent(state: QAState) -> QAState:
    """④ 语言组织：输出「证据 → 推论 → 结论」结构化推理链，写入 QAState。"""
    view = _profile_view(state)
    evidence = [_evidence_brief(k) for k in state.evidences]
    inference = _inference(state, view)
    state.reasoning_chain = {
        "version": CHAIN_VERSION,
        "trace_id": state.trace_id,
        "intent": state.intent,
        "intent_label": state.intent_label,
        "profile": view,
        "evidence": evidence,
        "inference": inference,
        "conclusion": state.final,
        "short_circuit": state.short_circuit,
        "steps": list(state.reasoning_trace),   # 组织前的完整状态轨迹，可回放
    }
    state.step(
        "组织（ComposerAgent / S3）：证据 %d 条 → 推论（%d 字） → 结论（%d 字）；"
        "结构化推理链写入 reasoning_chain，回答文本未改写。"
        % (len(evidence), len(inference), len(state.final or ""))
    )
    return state
