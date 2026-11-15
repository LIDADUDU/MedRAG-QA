"""轻量自研编排层（S1 建立，S2 接入检索与生成执行器，S2.5 配置化，
S3 接入语言组织，S4 接入审核闭环与最多 1 次否决回环）。

评审稿 §3④：metagpt Team 面向线性 SOP 与消息广播，而本系统需要条件路由
（意图分流）、并行（KG + 文档双路）、回环（审核否决后重检索）。因此 Agent
层沿用纯函数 fn(state) -> state 的封装范式，编排层不套 metagpt Team；
流程稳定后再评估是否包装。

阶段接入状态：
    ① intent_agent      S1 已接入（唯一决策点）；S2.5 起读 config/intent_routing.yaml
    ② retrieval_agent   S2 已接入：见 utils/retrieval.py，按 plan 调 retrieve()
    ③ generation_agent  S2 已接入：生成执行器（工具层 compose 的薄封装）
    ④ ComposerAgent     S3 已接入：结构化 CoT（证据 → 推论 → 结论）
    ⑤ ReviewAgent       S4 已接入：事实核查 / 逻辑一致 / 医学规范 + 否决回环
    Doc-RAG 双路       S5 待接入：外源文档 + 节点级溯源

S2 起 answer_question() 不再是线上入口，/qa 统一走 run_qa(state, fetcher)。
S2.5：分类体系 / 检索策略 / 回复偏向 / 阈值 / 拒答文案统一由
utils/routing_config.py 单点读取配置，Agent 只消费 QAState。
S3：ComposerAgent 不调用大模型、不改写回答文本，只把已落盘的证据与状态序列
组织成三段推理链，保证 P1/S1/S2/S2.5 的回答文本消融基线逐字可比。
S4：ReviewAgent 同样不调用大模型、不改写回答文本；否决时由本层负责
「放宽检索 → 重检索 → 重生成 → 重组织 → 重审核」的回环，次数上限来自
config/intent_routing.yaml 的 review.max_retry（默认 1）。被回环干预的
记录在 qa_log.review.retries 中标记，消融实验可据此单独分组。
"""
import time

from .qa_state import QAState
from .intent import (
    classify_intent,
    get_route,
    should_short_circuit,
)
from .retrieval import retrieval_agent
from .composer import composer_agent
from .review import review_agent, get_review_settings
from .routing_config import get_fixed_reply, get_settings


# ---- S5-UI：阶段级流式事件（/qa/stream 消费；/qa 不传回调时完全 no-op）----
STAGE_LABELS = {
    1: "意图识别",
    2: "知识检索",
    3: "答案生成",
    4: "推理组织",
    5: "审核闭环",
}


def _stage_detail(state: QAState, stage: int) -> dict:
    """阶段完成后的可展开详情快照：只读 state，不写回任何字段。"""
    if stage == 1:
        r = state.intent_result
        profile = state.profile
        if profile is not None and not hasattr(profile, "to_dict"):
            profile = dict(vars(profile))
        elif profile is not None:
            profile = profile.to_dict()
        return {
            "intent": state.intent,
            "intent_label": state.intent_label,
            "confidence": round(r.confidence, 3) if r else None,
            "method": r.method if r else None,
            "note": r.note if r else "",
            "short_circuit": state.short_circuit,
            "plan": state.plan.to_dict() if state.plan else None,
            "profile": profile,
        }
    if stage == 2:
        return {
            "retrieval_meta": state.retrieval_meta or None,
            "n_knowledges": len(state.evidences),
            "knowledges": list(state.evidences),
        }
    if stage == 3:
        return {
            "answer": state.final,
            "prompt_profile": state.prompt_profile or None,
        }
    if stage == 4:
        return {"reasoning_chain": state.reasoning_chain or None}
    if stage == 5:
        return {"review": state.review or None, "confidence": state.confidence}
    return {}


def _emit_stage(on_stage, state: QAState, stage: int, elapsed: float,
                *, kind: str = "stage", attempt: int = 0, trace=None) -> None:
    """推一条阶段事件。on_stage 为 None 时零开销、零副作用。

    事件构造与推送的任何异常都不影响问答主链路（流式只是可观测性旁路）。
    """
    if on_stage is None:
        return
    try:
        detail = _stage_detail(state, stage)
    except Exception:
        detail = {}
    payload = {
        "kind": kind,
        "stage": stage,
        "label": STAGE_LABELS.get(stage, "处理中"),
        "elapsed": round(float(elapsed), 3),
        "attempt": attempt,
        "trace": list(trace or []),
        "detail": detail,
    }
    try:
        on_stage(payload)
    except Exception:
        pass


def intent_agent(state: QAState) -> QAState:
    """① 意图中枢：流程第一个节点、唯一决策点。

    产出 IntentResult → RetrievalPlan + PromptProfile；
    非医学 / 超范围且置信度达标时短路，不进入检索与生成。
    """
    t0 = time.time()
    result = classify_intent(state.question)
    state.intent_s = time.time() - t0
    state.intent_result = result

    route = get_route(result.intent)
    state.intent_label = route.label
    state.plan = route.plan
    state.profile = route.profile
    state.step(
        f"① 意图中枢：{route.label}（{result.intent}｜{result.method}，"
        f"置信度 {result.confidence:.2f}）— {result.note}"
    )

    if should_short_circuit(result):
        state.short_circuit = True
        state.final = get_fixed_reply(get_settings()["short_circuit_intent"])
        state.step("② 路由：非医学 / 超范围短路，不调用知识检索与大模型。")
    else:
        state.step(
            f"② 路由：检索方向={route.plan.focus}、top_k={route.plan.top_k}；"
            f"回复偏向=「{route.profile.answer_skeleton}」；受众={state.user_level}。"
        )
    return state


def generation_agent(state: QAState, fetcher) -> QAState:
    """③ 生成执行器：把检索证据 + PromptProfile 交给工具层生成答案。

    S3 的 ComposerAgent 在此之后组织结构化 CoT；本节点只负责生成原始回答，
    不改写文本，保证与 S2.5 消融基线逐字可比。
    """
    if state.short_circuit:
        return state
    t0 = time.time()
    answer, steps, meta = fetcher.generate_answer(
        state.question, state.evidences,
        user_level=state.user_level,
        profile=state.profile,
        intent_label=state.intent_label,
    )
    state.generation_s = time.time() - t0
    state.draft = answer
    state.final = answer
    state.prompt_profile = meta['prompt_profile']
    for s in steps:
        state.step(s)
    return state


def review_phase(state: QAState, fetcher, on_stage=None) -> QAState:
    """⑤ 审核闭环：三类检查 + 最多 max_retry 次否决回环。

    评审稿 §4：「否决时回环到检索或组织，最多 1 次，超时降级为『标注存疑 +
    依据不足』」。回环只放宽检索深度 / 关闭 rerank 阈值，不改 system prompt、
    不改意图、不改生成工具层；用尽仍不通过则 verdict=reject 并写 caveat，
    **不改写 state.final**。

    on_stage 仅用于 /qa/stream 的阶段事件旁路上报；/qa 不传时，判定逻辑、
    回环次数与产物与 S4 完全一致。
    """
    if state.short_circuit:
        t0 = time.time()
        mark = len(state.reasoning_trace)
        review_agent(state)
        _emit_stage(on_stage, state, 5, time.time() - t0,
                    trace=state.reasoning_trace[mark:])
        return state

    c = get_review_settings()
    max_retry = max(0, int(c.get("max_retry", 1)))
    attempts = 0
    history = []
    while True:
        t0 = time.time()
        mark = len(state.reasoning_trace)
        review_agent(state, retries=attempts, history=history)
        r = state.review or {}
        if not c.get("enabled", True) or r.get("verdict") != "revise" or attempts >= max_retry:
            _emit_stage(on_stage, state, 5, time.time() - t0, attempt=attempts,
                        trace=state.reasoning_trace[mark:])
            break

        factual = (r.get("checks") or {}).get("factual_support") or {}
        history.append({
            "attempt": attempts + 1,
            "verdict": "revise",
            "confidence": r.get("confidence"),
            "reason": factual.get("detail"),
        })
        attempts += 1

        # 回环前保存分阶段耗时（retrieval_agent / generation_agent 会覆盖）
        r_before, g_before = state.retrieval_s, state.generation_s
        if state.plan:
            if c.get("retry_disable_threshold", True):
                state.plan.rerank_threshold = None
            state.plan.top_k = min(30, int(state.plan.top_k or 3)
                                   + int(c.get("retry_top_k_bonus", 2)))
            state.step(
                "⑤ 审核否决：第 %d 次回环（top_k=%d、rerank 阈值关闭）→ 重检索 / 重生成 / 重组织。"
                % (attempts, state.plan.top_k)
            )
        retrieval_agent(state, fetcher)
        generation_agent(state, fetcher)
        composer_agent(state)
        state.retrieval_s += r_before
        state.generation_s += g_before
        # 回环事件只标记「第 n 次回环」，不新增阶段卡片；最终态由 done 事件统一覆盖。
        _emit_stage(on_stage, state, 5, time.time() - t0, kind="retry",
                    attempt=attempts, trace=state.reasoning_trace[mark:])

    r = state.review or {}
    if r.get("verdict") == "revise":
        # 回环次数用尽仍未通过：评审稿要求的「标注存疑 + 依据不足」降级
        r["verdict"] = "reject"
        r["caveat"] = c.get("caveat") or r.get("caveat")
        state.step("⑤ 审核：回环用尽仍依据不足，降级为「标注存疑 + 依据不足」（未改写回答）。")
    r["retries"] = attempts
    r["retry_history"] = history
    return state


def run_qa(state: QAState, fetcher, on_stage=None) -> QAState:
    """S4 完整编排入口：意图 →（短路 | 检索 → 生成 → 组织）→ 审核闭环。

    ComposerAgent 对短路路径同样输出一条「拒答推理链」；ReviewAgent 对短路
    路径给出固定可信分，保证前端与日志口径一致。

    S5-UI：可选 on_stage 回调把 ①~⑤ 的阶段完成事件推给 /qa/stream。
    /qa 不传该参数，Agent 调用顺序、入参与产物保持与 S4 完全一致；
    prompt / 检索 / 生成三层零改动，消融可比性不受影响。
    """
    def _run(stage, fn, *args):
        t0 = time.time()
        mark = len(state.reasoning_trace)
        fn(*args)
        _emit_stage(on_stage, state, stage, time.time() - t0,
                    trace=state.reasoning_trace[mark:])

    _run(1, intent_agent, state)
    if state.short_circuit:
        for s in (2, 3):
            _emit_stage(on_stage, state, s, 0.0, kind="skipped")
        _run(4, composer_agent, state)
        review_phase(state, fetcher, on_stage=on_stage)
        return state
    _run(2, retrieval_agent, state, fetcher)
    _run(3, generation_agent, state, fetcher)
    _run(4, composer_agent, state)
    review_phase(state, fetcher, on_stage=on_stage)
    return state


def run_intent_phase(state: QAState) -> QAState:
    """S1 编排入口，保留供消融与单测使用。"""
    return intent_agent(state)
