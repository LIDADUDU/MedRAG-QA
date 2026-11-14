"""轻量自研编排层（S1）。

评审稿 §3④：metagpt Team 面向线性 SOP 与消息广播，而本系统需要条件路由
（意图分流）、并行（KG + 文档双路）、回环（审核否决后重检索）。因此 Agent
层沿用纯函数 fn(state) -> state 的封装范式，编排层不套 metagpt Team；
流程稳定后再评估是否包装。

本阶段只接入第一个节点（意图中枢）。S2–S4 依次在此追加：
    ③ retrieval_agent(state)  按 plan 调 query_knowledge / 图扩展 / rerank 阈值
    ④ composer_agent(state)   结构化 CoT 组织语言
    ⑤ review_agent(state)     事实核查 / 逻辑一致 / 医学规范 + 否决回环
当前 ③④ 仍由 utils.generate.answer_question() 单函数承担，由 web/api/main.py
把它返回的两步轨迹并入 state.reasoning_trace。
"""
import time

from .qa_state import QAState
from .intent import (
    OUT_OF_SCOPE_REPLY,
    classify_intent,
    get_route,
    should_short_circuit,
)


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
        state.final = OUT_OF_SCOPE_REPLY
        state.step("② 路由：非医学 / 超范围短路，不调用知识检索与大模型。")
    else:
        state.step(
            f"② 路由：检索方向={route.plan.focus}、top_k={route.plan.top_k}；"
            f"回复偏向=「{route.profile.answer_skeleton}」。"
        )
    return state


def run_intent_phase(state: QAState) -> QAState:
    """S1 编排入口。后续阶段把它扩展为完整 run_qa(state)。"""
    return intent_agent(state)
