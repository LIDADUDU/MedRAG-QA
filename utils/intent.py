"""IntentAgent：意图中枢（S1 建立，S2.5 配置化）。

1030 组会意见 ④：意图判断实际上是问题的分类，意图决定检索方向和回复偏向，
是关注重点。架构上把它放在**流程第一个节点、唯一决策点**（评审稿 §3①），
其余节点都是执行器。

实现：规则优先（零延迟、可解释）→ 未命中时用本地 qwen2.5 做 few-shot
严格 JSON 分类 → 任何异常降级为 general 通用路径。首版不训练分类器。

S2.5：分类体系、路由参数、回复偏向、阈值、规则关键词、LLM 类别清单与
固定拒答文案全部迁入 config/intent_routing.yaml，由 utils/routing_config.py
单点读取并按 mtime 热更新。加一类意图（如 KUAKE-QIC 的「就医建议」）只需改
配置文件，本文件零改动。配置损坏时自动回退上一份有效配置或内置最小表，
绝不把 /qa 变成 500。

LLM 调用选择 urllib 直调 Ollama /api/generate（而非 langchain Ollama 封装）：
  ① 可设显式 timeout —— 前置节点绝不能拖垮整条 /qa 链路；
  ② 可用 format=json 强制输出合法 JSON；
  ③ 不引入隐式重试与封装版本差异。
生成答案仍沿用 utils/generate.py 里原有的 langchain 通道，互不影响。

意图与双受众正交：intent 决定检索策略与回答骨架，user_level 决定术语密度 /
解释深度 / 免责强度。短路判定带置信度下限，宁可不短路也不误拒医学问题。
"""
import json
import re
import urllib.request
from typing import Optional

from .qa_state import IntentResult
from .routing_config import (
    get_filters,
    get_llm_prompt,
    get_route,
    get_routes,
    get_rules,
    get_settings,
)


def _rule_classify(question: str) -> Optional[IntentResult]:
    """规则分类；返回 None 表示规则未命中，交给 LLM 兜底。"""
    cfg = get_settings()
    medical_hint_re, out_of_scope_res = get_filters()
    routes = get_routes()
    q = question.strip().lower()
    q_norm = re.sub(r"[\s，。！？、,.!?~：:；;（）()「」\"']", "", q)
    if not q_norm:
        return IntentResult(cfg["short_circuit_intent"], 0.95, "rule", note="空问题")

    if not medical_hint_re.search(q_norm):
        for pat in out_of_scope_res:
            if pat.search(q_norm):
                return IntentResult(
                    cfg["short_circuit_intent"], 0.95, "rule", matched=pat.pattern[:40],
                    note="规则命中：非医学 / 闲聊 / 系统自指",
                )

    for intent, kws in get_rules():
        for kw in kws:
            if kw in q_norm:
                route = routes[intent]
                return IntentResult(
                    intent, 0.88, "rule", matched=kw,
                    risk_flag=route.risk_flag,
                    note=f"规则命中关键词「{kw}」→ {route.label}",
                )
    return None


def _llm_classify(question: str) -> IntentResult:
    """few-shot 严格 JSON 兜底。任何异常由 classify_intent 统一降级。"""
    cfg = get_settings()
    prompt = get_llm_prompt().replace("{q}", question)
    body = json.dumps({
        "model": cfg["intent_model"],
        "prompt": prompt,
        "format": "json",
        "stream": False,
        "options": {"temperature": 0},
    }, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        cfg["ollama_url"], data=body,
        headers={"Content-Type": "application/json"}, method="POST",
    )
    with urllib.request.urlopen(req, timeout=int(cfg["llm_timeout"])) as resp:
        raw = resp.read().decode("utf-8")
    text = json.loads(raw).get("response", "")
    m = re.search(r"\{[^{}]*\}", text, re.S)
    if not m:
        raise ValueError("LLM 未返回 JSON 对象")
    d = json.loads(m.group(0))
    intent = str(d.get("intent", "")).strip()
    routes = get_routes()
    if intent not in routes:
        raise ValueError(f"LLM 返回未知意图: {intent}")
    conf = float(d.get("confidence", 0.5))
    conf = max(0.0, min(1.0, conf))
    return IntentResult(
        intent=intent, confidence=conf, method="llm",
        risk_flag=routes[intent].risk_flag,
        note=f"LLM 分类 → {routes[intent].label}：{str(d.get('reason', ''))[:30]}",
    )


def classify_intent(question: str) -> IntentResult:
    """意图中枢总入口：规则 → LLM → 降级。绝不抛异常、绝不阻断 /qa。"""
    cfg = get_settings()
    fb = str(cfg["fallback_intent"])
    min_conf = float(cfg["llm_min_confidence"])
    try:
        r = _rule_classify(question)
        if r is not None:
            return r
        r = _llm_classify(question)
        if r.confidence < min_conf:
            # 11.15 实测：9 类覆盖不到的问题（如药代动力学「半衰期」）会被
            # LLM 硬塞进最接近的一类且置信度极低。与其让低置信度结果驱动
            # 检索策略与免责偏向，不如退回通用路径，并把原判留在 note 里
            # 供后续评测分析。
            return IntentResult(
                intent=fb, confidence=r.confidence, method="fallback",
                note=f"LLM 置信度 {r.confidence:.2f} < {min_conf}，"
                     f"放弃原判「{r.intent}」，降级为通用检索路径",
            )
        return r
    except Exception as e:
        return IntentResult(
            intent=fb, confidence=0.30, method="fallback",
            note=f"意图分类降级（{type(e).__name__}）：走通用检索路径，不短路",
        )


def should_short_circuit(result: IntentResult) -> bool:
    """双重保险：低置信度的非医学判定不短路，避免误拒医学问题。"""
    cfg = get_settings()
    return (result.intent == cfg["short_circuit_intent"]
            and result.confidence >= float(cfg["short_circuit_min_confidence"]))


__all__ = [
    "classify_intent", "get_route", "should_short_circuit",
]
