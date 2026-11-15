"""S2.5：意图路由配置的唯一读取入口。

设计依据：11.14 架构评审 §3「意图是唯一决策点」+ S2.5 决策「配置化」。
config/intent_routing.yaml 是分类体系、检索策略、回复偏向、阈值与规则关键词的
**单一数据源**；本模块负责读取 → 校验 → 构建 Route 对象 → 注入 QAState，
各 Agent 只消费 QAState.plan / profile，不各自读文件。

三个必须保证的性质：
  ① 热更新：uvicorn --reload 只监听 .py，改 .yaml 不会触发重载，因此按
     (mtime_ns, size) 失效缓存；改配置无需重启服务。
  ② fail-safe：解析失败 / 文件缺失 / 值域错误时保留上一份有效配置，首次
     失败则回退到内置最小表（general + out_of_scope），绝不把 /qa 变成 500。
  ③ 可比性：默认配置里的 bias / reply_style / 拒答文本与 P1/S1/S2 逐字一致，
     system prompt 合成逻辑不变，消融 baseline 仍可直接对比。
"""
from __future__ import annotations

import logging
import os
import re
import threading
from pathlib import Path
from typing import Any, Dict, List, Tuple

import yaml

from .qa_state import PromptProfile, RetrievalPlan, Route

logger = logging.getLogger(__name__)

_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = _ROOT / "config" / "intent_routing.yaml"

FOCUS_VALUES = {"entity", "knowledge", "relation", "none"}
RISK_LEVELS = {"low", "medium", "high", "none"}
REQUIRED_SETTINGS = (
    "intent_model", "ollama_url", "llm_timeout",
    "short_circuit_min_confidence", "llm_min_confidence",
    "fallback_intent", "short_circuit_intent",
    "focus_candidate_k", "max_candidate_k",
)
REQUIRED_INTENT_FIELDS = (
    "name", "label", "focus", "top_k", "reply_style", "bias", "risk_level",
)


class RoutingConfigError(ValueError):
    """配置不合法；由 _ensure_loaded 捕获并降级，不向 /qa 抛出。"""


_LOCK = threading.Lock()
_CACHE: Dict[str, Any] = {"key": None, "bundle": None}


def _build(data: Any) -> Dict[str, Any]:
    """校验原始 dict 并构建运行时 bundle。任何不合法处抛 RoutingConfigError。"""
    if not isinstance(data, dict):
        raise RoutingConfigError("根节点必须是映射")

    settings = data.get("settings") or {}
    for key in REQUIRED_SETTINGS:
        if key not in settings:
            raise RoutingConfigError("settings 缺少 %s" % key)
    fck = settings["focus_candidate_k"]
    if not isinstance(fck, dict) or not FOCUS_VALUES.issubset(set(fck)):
        raise RoutingConfigError("focus_candidate_k 必须覆盖 entity/knowledge/relation/none")
    for k, v in fck.items():
        int(v)
    if int(settings["max_candidate_k"]) <= 0:
        raise RoutingConfigError("max_candidate_k 必须为正整数")
    for key in ("llm_min_confidence", "short_circuit_min_confidence"):
        v = float(settings[key])
        if not 0.0 < v <= 1.0:
            raise RoutingConfigError("%s 必须在 (0, 1] 内" % key)
    if int(settings["llm_timeout"]) <= 0:
        raise RoutingConfigError("llm_timeout 必须为正整数")

    intents = data.get("intents")
    if not isinstance(intents, list) or not intents:
        raise RoutingConfigError("intents 必须是非空列表")

    routes: Dict[str, Route] = {}
    visible: List[Dict[str, Any]] = []
    short_names: List[str] = []
    for it in intents:
        if not isinstance(it, dict):
            raise RoutingConfigError("intents 每一项必须是映射")
        for f in REQUIRED_INTENT_FIELDS:
            if f not in it:
                raise RoutingConfigError("意图 %r 缺少 %s" % (it.get("name"), f))
        name = str(it["name"])
        if name in routes:
            raise RoutingConfigError("意图名称重复: %s" % name)
        if it["focus"] not in FOCUS_VALUES:
            raise RoutingConfigError("%s 的 focus 不合法: %r" % (name, it["focus"]))
        if it["risk_level"] not in RISK_LEVELS:
            raise RoutingConfigError("%s 的 risk_level 不合法: %r" % (name, it["risk_level"]))
        top_k = int(it["top_k"])
        if not 0 <= top_k <= 30:
            raise RoutingConfigError("%s 的 top_k 超出 [0, 30]" % name)
        thr = it.get("rerank_threshold")
        if thr is not None:
            thr = float(thr)
            if not 0.0 <= thr <= 1.0:
                raise RoutingConfigError("%s 的 rerank_threshold 超出 [0, 1]" % name)

        plan = RetrievalPlan(
            focus=str(it["focus"]), top_k=top_k,
            rerank_threshold=thr,
            expand_graph=bool(it.get("expand_graph", True)),
            note=str(it.get("note", "")),
        )
        profile = PromptProfile(
            answer_skeleton=str(it["reply_style"]),
            bias=str(it.get("bias", "")),
            risk_level=str(it["risk_level"]),
            disclaimer=bool(it.get("disclaimer", False)),
        )
        routes[name] = Route(
            label=str(it["label"]), plan=plan, profile=profile,
            short_circuit=bool(it.get("short_circuit", False)),
            risk_flag=(it["risk_level"] == "high"),   # 枚举 → 旧 bool，下游零改动
        )
        if it.get("llm_visible", True):
            visible.append(it)
        if it.get("short_circuit", False):
            short_names.append(name)

    fb = str(settings["fallback_intent"])
    sc = str(settings["short_circuit_intent"])
    if fb not in routes:
        raise RoutingConfigError("fallback_intent %r 不在 intents 中" % fb)
    if sc not in routes:
        raise RoutingConfigError("short_circuit_intent %r 不在 intents 中" % sc)
    if len(short_names) > 1:
        raise RoutingConfigError("只能有一个 short_circuit=true 的意图")
    if not routes[sc].short_circuit:
        raise RoutingConfigError("short_circuit_intent 必须指向 short_circuit=true 的意图")

    rules: List[Tuple[str, List[str]]] = []
    for r in (data.get("rules") or []):
        name = str((r or {}).get("intent", ""))
        if name not in routes:
            raise RoutingConfigError("rules 引用了未知意图 %r" % name)
        kws = (r or {}).get("keywords") or []
        if not isinstance(kws, list) or not kws:
            raise RoutingConfigError("%s 的 keywords 必须是非空列表" % name)
        rules.append((name, [str(k) for k in kws]))

    for it in visible:
        if not it.get("llm_description"):
            raise RoutingConfigError("llm_visible 的意图 %s 缺少 llm_description" % it["name"])
    class_lines = ["- %s %s" % (it["name"], it["llm_description"]) for it in visible]
    n_medical = len(visible) - sum(1 for it in visible if it.get("short_circuit", False))
    template = str((data.get("llm") or {}).get("prompt_template", ""))
    llm_prompt = (template.replace("{classes}", "\n".join(class_lines))
                          .replace("{n_medical}", str(n_medical)))

    flt = data.get("filters") or {}
    medical_hint_re = re.compile(str(flt.get("medical_hint_regex", "")))
    out_of_scope_res = [re.compile(str(p)) for p in (flt.get("out_of_scope_regexes") or [])]

    settings_out = dict(settings)
    settings_out["version"] = data.get("version", 0)
    return {
        "routes": routes,
        "settings": settings_out,
        "rules": rules,
        "medical_hint_re": medical_hint_re,
        "out_of_scope_res": out_of_scope_res,
        "llm_prompt": llm_prompt,
        "fixed_replies": dict(data.get("fixed_replies") or {}),
        "qic_mapping": dict(data.get("qic_mapping") or {}),
        # S4：审核规则参数与路由参数同走单一配置源，改 YAML 即热更新。
        # 值域由 utils/review.py 的 DEFAULT_REVIEW 兜底，任何缺项都不阻断 /qa。
        "review": dict(data.get("review") or {}),
        # S5a：Doc-RAG 双路开关与融合参数。缺段时为 {}，由
        # utils/doc_retrieval.py 的 DEFAULTS 兜底（默认 enabled=False）。
        "doc_retrieval": dict(data.get("doc_retrieval") or {}),
    }


def _minimal_data() -> Dict[str, Any]:
    """配置缺失/损坏时的内置最小表：所有问题走通用路径，仍可回答、绝不 500。"""
    return {
        "version": 0,
        "settings": {
            "intent_model": "qwen2.5",
            "ollama_url": "http://127.0.0.1:11434/api/generate",
            "llm_timeout": 25,
            "short_circuit_min_confidence": 0.70,
            "llm_min_confidence": 0.50,
            "fallback_intent": "general",
            "short_circuit_intent": "out_of_scope",
            "focus_candidate_k": {"entity": 20, "knowledge": 30, "relation": 40, "none": 0},
            "max_candidate_k": 60,
        },
        "intents": [
            {"name": "general", "label": "通用医学咨询（降级）", "focus": "entity",
             "top_k": 3, "reply_style": "按依据组织",
             "bias": "依据所提供知识分点作答，若依据不足请明确说明无法回答。",
             "risk_level": "low", "disclaimer": True,
             "llm_visible": True, "llm_description": "通用医学咨询"},
            {"name": "out_of_scope", "label": "非医学/超范围", "focus": "none",
             "top_k": 0, "expand_graph": False, "reply_style": "固定应答 / 明确拒答",
             "bias": "", "risk_level": "none", "disclaimer": False,
             "short_circuit": True, "llm_visible": False},
        ],
        "rules": [],
        "filters": {
            "medical_hint_regex": "病|药|症|治疗|检查|诊断|健康|医|癌|炎|糖|血压|手术|剂|疫苗|感染|孕|禁忌",
            "out_of_scope_regexes": [r"^(你好|您好|hi|hello|嗨|哈喽|谢谢|多谢|感谢|再见|拜拜|在吗)$"],
        },
        "llm": {
            "prompt_template": (
                "把用户问题归入且仅归入以下类别之一：\n{classes}\n"
                "只输出 JSON：{\"intent\": \"英文类别\", \"confidence\": 0.0}\n"
                "用户问题：{q}\nJSON："
            ),
        },
        "fixed_replies": {
            "out_of_scope": "（路由配置不可用，已启用最小降级表）您的问题暂未进入医学知识检索。",
        },
        "qic_mapping": {"enabled": False, "aliases": {}},
        "doc_retrieval": {"enabled": False},
    }


def _ensure_loaded() -> Dict[str, Any]:
    """按 (mtime_ns, size) 失效缓存；失败保留上一份有效配置或内置最小表。"""
    try:
        st = os.stat(CONFIG_PATH)
        key: Any = (st.st_mtime_ns, st.st_size)
    except OSError:
        key = ("missing",)
    with _LOCK:
        if _CACHE["bundle"] is not None and _CACHE["key"] == key:
            return _CACHE["bundle"]
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as fp:
                data = yaml.safe_load(fp)
            bundle = _build(data)
            _CACHE["bundle"], _CACHE["key"] = bundle, key
            return bundle
        except Exception as e:
            logger.warning(
                "routing config load failed (%s: %s); %s",
                type(e).__name__, e,
                "keeping last valid config" if _CACHE["bundle"] else "using built-in fallback",
            )
            if _CACHE["bundle"] is None:
                _CACHE["bundle"] = _build(_minimal_data())
            _CACHE["key"] = key
            return _CACHE["bundle"]


def get_settings() -> Dict[str, Any]:
    return _ensure_loaded()["settings"]


def get_routes() -> Dict[str, Route]:
    return _ensure_loaded()["routes"]


def get_route(intent: str) -> Route:
    b = _ensure_loaded()
    return b["routes"].get(intent) or b["routes"][b["settings"]["fallback_intent"]]


def get_rules() -> List[Tuple[str, List[str]]]:
    return _ensure_loaded()["rules"]


def get_filters() -> Tuple[Any, List[Any]]:
    b = _ensure_loaded()
    return b["medical_hint_re"], b["out_of_scope_res"]


def get_llm_prompt() -> str:
    return _ensure_loaded()["llm_prompt"]


def get_fixed_reply(name: str) -> str:
    return _ensure_loaded()["fixed_replies"].get(name, "")


def get_qic_mapping() -> Dict[str, Any]:
    """S6 离线评测层使用；线上不消费。"""
    return _ensure_loaded()["qic_mapping"]


def get_review_config() -> Dict[str, Any]:
    """S4 ReviewAgent 的审核阈值 / 词表 / 回环参数；缺项由 review.DEFAULT_REVIEW 补齐。"""
    return _ensure_loaded()["review"]


def get_doc_retrieval() -> Dict[str, Any]:
    """S5a Doc-RAG 双路开关与融合参数；缺项由 doc_retrieval.DEFAULTS 补齐。"""
    return _ensure_loaded()["doc_retrieval"]


def config_path() -> str:
    return str(CONFIG_PATH)


def reload_now() -> Dict[str, Any]:
    """测试/运维用：强制丢弃缓存重新读取（正常请求不需要调用）。"""
    with _LOCK:
        _CACHE["key"] = None
    return _ensure_loaded()
