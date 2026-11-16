"""ReviewAgent（S4）：审核闭环 —— 事实核查 / 逻辑一致性 / 医学规范性。

评审稿 §4 ④ / §5 S4：
    「审核 Agent 三类检查沿用 1030 组会文档：事实核查（结论是否由 evidences
    支撑）、逻辑一致性（CoT 与答案是否自洽）、医学规范性（术语 / 证据等级 /
    免责边界）。否决时回环到检索或组织，最多 1 次，超时降级为『标注存疑 +
    依据不足』。」可验证产出：故意注入错误依据时能拦截。

设计取舍（关系到消融实验与线上安全，勿轻易改动）：
  ① 本 Agent **不调用大模型**。审核模型选型（评审稿 §6 待决策点 3，glm4
     判官）尚未拍板；S4 先落地确定性规则层：可解释、可回放、可离线评测、
     零额外 LLM 调用、零额外延迟。config 里的 llm_judge 是 S4.5 预留，
     当前 enabled=false 且不生效。
  ② 本 Agent **不改写 state.final**。审核不通过只写入 review.verdict /
     confidence / caveat，由前端醒目提示；这样 S3 及更早阶段的回答文本
     消融基线仍逐字可比。评审稿的「标注存疑」按字面实现为标注，而非改答案。
  ③ 三类检查只读 S3 已落盘的 reasoning_chain、S2 的 retrieval_meta 与
     state.profile，不重新检索、不重新生成；回环由 orchestrator 负责。
  ④ 全部阈值 / 词表走 config/intent_routing.yaml 的 review 段，缺项由
     DEFAULT_REVIEW 兜底；任何内部异常降级为 verdict=error，绝不把 /qa
     变成 500。

verdict 语义：
    pass    三类检查无 fail 且 confidence ≥ pass_threshold
    flagged 三类检查无 fail 但 confidence 偏低（标注存疑，不回环）
    revise  事实核查 fail（可通过放宽检索修复）→ 触发回环，最多 max_retry 次
    reject  逻辑一致性 / 医学规范性硬失败，或回环用尽仍为 revise（不回环）
    skipped 非医学短路：未检索未生成，固定拒答视为可信
"""
from __future__ import annotations

import json
import os
import re
import time
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

from .qa_state import QAState
from .routing_config import get_review_config

REVIEW_VERSION = 1

CHECK_LABELS = {
    "factual_support": "事实核查",
    "logic_consistency": "逻辑一致性",
    "medical_compliance": "医学规范性",
}

# 配置缺项 / 内置最小表降级时的安全默认值（与 YAML review 段保持同口径）
DEFAULT_REVIEW: Dict[str, Any] = {
    "enabled": True,
    "max_retry": 1,
    "min_support_ratio": 0.12,
    "min_answer_chars": 10,
    "refusal_head_chars": 80,
    "pass_threshold": 0.60,
    "base_score": 1.00,
    "warn_penalty": 0.12,
    "fail_penalty": 0.30,
    "no_evidence_penalty": 0.25,
    "relaxed_penalty": 0.10,
    "short_circuit_confidence": 0.95,
    "retry_top_k_bonus": 2,
    "retry_disable_threshold": True,
    "caveat": "审核提示：依据不足或存在存疑项，请结合临床判断谨慎参考，必要时咨询专科医师。",
    "absolute_claim_patterns": ["保证治愈", "根治", "百分百", "100%", "绝对安全",
                                "无需就医", "自行停药", "包治", "一定能治好"],
    "disclaimer_patterns": ["遵医嘱", "咨询医生", "咨询医师", "就医", "医生指导",
                            "医师指导", "专业医师", "临床判断", "不建议自行", "请在医生"],
    "honest_refusal_patterns": ["无法回答", "依据不足", "知识不足", "暂无", "没有找到",
                                "不足以", "不能据此", "未提供"],
}


def get_review_settings() -> Dict[str, Any]:
    """单点读取 + 缺项兜底；与路由配置共用 mtime 热更新缓存。"""
    c = dict(DEFAULT_REVIEW)
    try:
        c.update(get_review_config() or {})
    except Exception:
        pass
    return c


def _grams(text: str) -> set:
    """中文 2-gram 集合：去掉空白与标点，保留汉字/字母/数字。"""
    s = re.sub(r"[\s\W_]+", "", text or "")
    if len(s) < 2:
        return set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def support_ratio(answer: str, evidences: List[str]) -> float:
    """结论 2-gram 在依据中的覆盖率。

    这是**字面支撑度**而非医学事实判定：医学场景不能让规则层冒充事实裁判，
    该指标只用来发现「结论完全脱离检索依据」这类可证伪的结构性问题。
    """
    a = _grams(answer)
    if not a:
        return 0.0
    e = set()
    for k in evidences or []:
        e |= _grams(k)
    if not e:
        return 0.0
    return round(len(a & e) / len(a), 3)


def _hits(text: str, patterns: List[str]) -> List[str]:
    return [p for p in (patterns or []) if p and p in (text or "")]


def _check_factual(state: QAState, c: Dict[str, Any]) -> Dict[str, Any]:
    """① 事实核查：结论是否由 evidences 支撑（可证伪的字面检查）。"""
    if state.short_circuit:
        return {"status": "skipped", "detail": "非医学短路：未检索、未生成，固定拒答无需事实核查",
                "metrics": {}}
    meta = state.retrieval_meta or {}
    n = len(state.evidences)
    ratio = support_ratio(state.final, state.evidences)
    thr = float(c["min_support_ratio"])
    metrics = {
        "n_evidence": n,
        "support_ratio": ratio,
        "min_support_ratio": thr,
        "threshold_relaxed": bool(meta.get("threshold_relaxed")),
        "score_max": meta.get("score_max"),
    }
    # 「主旨是诚实拒答」：措辞必须出现在开头，避免长答案里顺带一句就绕过检查。
    # 此时系统根本没有给出医学结论，不应再要求「结论由依据支撑」，
    # 否则会把正确的拒答误判为脱离依据、白白触发一次否决回环（线上实测发现）。
    head = (state.final or "")[:int(c["refusal_head_chars"])]
    refused = bool(_hits(head, c["honest_refusal_patterns"]))
    metrics["honest_refusal"] = refused
    if n == 0:
        status = "warn" if refused else "fail"
        detail = ("0 条依据，但结论已明确声明无法回答（诚实拒答）" if refused
                  else "0 条依据却给出实质性结论，判定为无支撑，需回环重检索")
    elif ratio < thr:
        if refused:
            status = "warn"
            detail = ("结论已声明依据不足（诚实拒答），覆盖率 %.3f 偏低属预期，不判脱离依据" % ratio)
        else:
            status = "fail"
            detail = "结论 2-gram 覆盖率 %.3f < %.2f，疑似脱离检索依据（可判定的证据缺失）" % (ratio, thr)
    elif metrics["threshold_relaxed"]:
        status = "warn"
        detail = "覆盖率 %.3f 达标，但 rerank 阈值已回退，依据质量偏低" % ratio
    else:
        status = "pass"
        detail = "覆盖率 %.3f ≥ %.2f，%d 条依据可支撑结论" % (ratio, thr, n)
    return {"status": status, "detail": detail, "metrics": metrics}


def _check_logic(state: QAState, c: Dict[str, Any]) -> Dict[str, Any]:
    """② 逻辑一致性：CoT 三段链与最终回答、轨迹、短路标记是否自洽。"""
    ch = state.reasoning_chain or {}
    problems: List[str] = []
    if not ch:
        problems.append("reasoning_chain 缺失（ComposerAgent 未产出）")
    else:
        if ch.get("conclusion") != state.final:
            problems.append("链内结论与最终回答不逐字一致")
        if not ch.get("inference"):
            problems.append("推论段缺失")
        if bool(ch.get("short_circuit")) != bool(state.short_circuit):
            problems.append("短路标记与推理链不一致")
        if len(ch.get("steps") or []) < 2:
            problems.append("状态轨迹不足 2 步，无法回放")
    if state.short_circuit and (state.evidences or state.generation_s):
        problems.append("短路路径仍触发了检索或生成")
    if not state.short_circuit and len((state.final or "").strip()) < int(c["min_answer_chars"]):
        problems.append("回答为空或过短，不足 %s 字" % c["min_answer_chars"])
    return {
        "status": "fail" if problems else "pass",
        "detail": "；".join(problems) if problems else "推理链三段齐全，结论与最终回答逐字一致，轨迹可回放",
        "metrics": {"n_steps": len(ch.get("steps") or []),
                    "chain_version": ch.get("version"),
                    "short_circuit": bool(state.short_circuit)},
    }


def _check_medical(state: QAState, c: Dict[str, Any]) -> Dict[str, Any]:
    """③ 医学规范性：绝对化用语拦截 + 高风险/患者受众的免责边界。"""
    if state.short_circuit:
        return {"status": "skipped", "detail": "非医学短路：固定拒答不含医学建议，无需规范检查",
                "metrics": {}}
    text = state.final or ""
    view = (state.reasoning_chain or {}).get("profile") or {}
    risk = view.get("risk_level") or getattr(state.profile, "risk_level", "low")
    need_disclaimer = bool(view.get("disclaimer")) or risk == "high" or state.user_level == "patient"
    absolute = _hits(text, c["absolute_claim_patterns"])
    disclaimer = _hits(text, c["disclaimer_patterns"])
    metrics = {
        "risk_level": risk,
        "needs_disclaimer": need_disclaimer,
        "absolute_claims": absolute,
        "disclaimer_hits": disclaimer,
    }
    if absolute:
        return {"status": "fail",
                "detail": "命中绝对化 / 保证性用语：%s（医学答复不得作疗效承诺）" % "、".join(absolute),
                "metrics": metrics}
    if need_disclaimer and not disclaimer:
        return {"status": "warn",
                "detail": "风险等级 %s / 受众 %s 要求免责边界，但回答未见遵医嘱或就医提示"
                          % (risk, state.user_level),
                "metrics": metrics}
    return {"status": "pass", "detail": "未见绝对化承诺；免责边界符合要求", "metrics": metrics}


# ---------------------------------------------------------------------------
# S4 越界 / grounding 标注层（data/eval/s4_grounding_design.md · 档 1）
#
# 核心设计决定（勿改）：结果只写入 state.review["grounding"]，**绝不进
# checks / warnings / score_breakdown**，不参与 _confidence()/_verdict()，
# 不改 state.final / 检索 / 生成 —— 120 题基准与全部消融基线保持可比。
# 档 1 = 只写日志（qa_log 全量留存），前端天然不可见；默认 enabled=false。
# L1 句子级字面支撑 + L2 实体级被引/语料覆盖；纯规则、零 LLM、只读输入。
# ---------------------------------------------------------------------------
GROUNDING_DEFAULTS: Dict[str, Any] = {
    "enabled": False,
    "annotate_only": True,            # 档 1 恒定只标注；档 2/3 另拍板（档 3 禁止）
    "min_sentence_support": 0.15,
    "min_sentence_chars": 12,
    "entity_suffix_check": True,
    "corpus_scope_check": True,       # 语料口径 = data/docs_gl/ 976 段（LB 暂不纳入）
    "exclude_disclaimer": True,
    "exclude_honest_refusal": True,
    "max_flagged_sentences": 5,
    "max_flagged_entities": 8,
}

# 免责 / 模板句白名单（grounding 专用；不得复用 disclaimer_patterns，
# 否则会改变 _check_medical 行为、破坏零行为变化）
_G_DISCLAIMER = (
    "遵医嘱", "咨询医生", "咨询医师", "就医", "医生指导", "医师指导",
    "专业医师", "专业医疗人员", "临床判断", "不建议自行", "请在医生",
    "最终诊断", "由专业", "以医生", "仅供参考",
)

# 与离线原型（prototype_grounding.py）同口径的「风险 token」信号
_G_RISK_PAT = re.compile(
    r"\d|《[^》]+》|[A-Za-z]{2,}|(?:格雷|他汀|单抗|抑制剂|活检|细胞学|测定|检查|评估|"
    r"方案|剂量|转诊|禁忌|适应证|并发症|随访|筛查|影像|穿刺|肿块|综合评估)"
)

# 实体抽取：正则后缀规则（prototype_entities.py 验证口径）+ jieba 后缀裁剪
_G_ENTITY_PATTERNS = {
    "drug": re.compile(r"[一-龥]{1,5}(?:格雷|他汀|单抗|沙坦|普利|地平|洛尔|替尼|霉素|西林|布洛芬|二甲双胍|胰岛素)"),
    "procedure": re.compile(r"[一-龥]{2,8}(?:细胞学|活检|穿刺|切除术|分子生物学检查|影像学检查|尿酮体检测|糖化血红蛋白)"),
    "title": re.compile(r"《[^》]{2,40}》"),
    "number": re.compile(r"\d+(?:\.\d+)?\s*(?:mg|mmHg|mmol/L|%|g/d|U|IU|次)"),
    "abbrev": re.compile(r"\b[A-Z]{2,}\b"),
}
_G_ENTITY_STOP = ("进行检查", "相关检查", "综合评估", "定期随访", "治疗策略",
                  "风险因素", "个体化", "临床判断")
_G_ENTITY_SUFFIXES = (
    "格雷", "他汀", "单抗", "沙坦", "普利", "地平", "洛尔", "替尼", "霉素", "西林",
    "布洛芬", "二甲双胍", "胰岛素", "抑制剂", "细胞学", "活检", "穿刺",
    "检查", "检测", "测定", "切除术", "移植术", "造影", "超声", "糖化血红蛋白",
)

_G_CORPUS = {"stamp": None, "text": None}
_G_JIEBA = {"ok": None}
_GL_CHUNKS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "data", "docs_gl", "chunks.jsonl")


def _gnorm(s: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s or ""))


def _g_clean(line: str) -> str:
    return re.sub(r"\*\*|`|^\s*[-*>\d]+[.、)\s]*", "", line).strip()


def _g_sentences(answer: str, min_chars: int) -> Tuple[List[str], int]:
    """按行 + 。！？；分句；返回（句子列表， 过滤掉的短句数）。"""
    out: List[str] = []
    n_short = 0
    for raw in (answer or "").split("\n"):
        line = _g_clean(raw)
        if len(line) < min_chars:
            if line:
                n_short += 1
            continue
        for seg in re.split(r"[。！？；!?;]", line):
            seg = seg.strip(" ，,：:")
            if len(seg) >= min_chars:
                out.append(seg)
            elif seg:
                n_short += 1
    return out, n_short


def _g_entities(text: str) -> set:
    out = set()
    for kind, pat in _G_ENTITY_PATTERNS.items():
        for m in pat.findall(text):
            e = _gnorm(m if isinstance(m, str) else m[0])
            if len(e) >= 2 and e not in _G_ENTITY_STOP:
                out.add((kind, e))
    # jieba 分词 + 后缀裁剪（s4 设计 §3 教训②）；jieba 不可用时静默降级为纯正则
    if _G_JIEBA["ok"] is None:
        try:
            import jieba  # noqa: F401
            _G_JIEBA["ok"] = True
        except Exception:  # noqa: BLE001
            _G_JIEBA["ok"] = False
    if _G_JIEBA["ok"]:
        import jieba
        for tok in jieba.cut(text or ""):
            tok = _gnorm(tok)
            if 2 <= len(tok) <= 12 and tok not in _G_ENTITY_STOP \
                    and tok.endswith(_G_ENTITY_SUFFIXES):
                out.add(("term", tok))
    return out


def _corpus_norm() -> str:
    """GL 976 段语料（只读）规范化拼接；进程内缓存 + mtime 失效。"""
    try:
        st = os.stat(_GL_CHUNKS)
        stamp = (st.st_mtime_ns, st.st_size)
    except OSError:
        return ""
    if _G_CORPUS["stamp"] == stamp and _G_CORPUS["text"] is not None:
        return _G_CORPUS["text"]
    parts: List[str] = []
    try:
        with open(_GL_CHUNKS, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    parts.append(str(json.loads(line).get("text") or ""))
                except Exception:  # noqa: BLE001
                    continue
    except OSError:
        return ""
    text = _gnorm("".join(parts))
    _G_CORPUS["stamp"] = stamp
    _G_CORPUS["text"] = text
    return text


def _grounding_core(answer: str, cited_texts: List[str], short_circuit: bool,
                    honest_refusal: bool, g: Dict[str, Any]) -> Dict[str, Any]:
    """grounding 纯函数：answer + 被引文本 → 标注 dict。状态只有 pass/warn/skipped。"""
    t0 = time.time()

    def _done(d: Dict[str, Any]) -> Dict[str, Any]:
        d.setdefault("version", 1)
        d.setdefault("enabled", True)
        d["elapsed_s"] = round(time.time() - t0, 4)
        return d

    if short_circuit:
        return _done({"status": "skipped", "reason": "short_circuit",
                      "excluded": {"short_circuit": 1}})
    if honest_refusal and g.get("exclude_honest_refusal", True):
        return _done({"status": "skipped", "reason": "honest_refusal",
                      "excluded": {"honest_refusal": 1}})
    min_chars = int(g.get("min_sentence_chars", 12))
    thr = float(g.get("min_sentence_support", 0.15))
    sents, n_short = _g_sentences(answer, min_chars)
    cited_pool: set = set()
    cited_norm = ""
    for t in cited_texts or []:
        cited_pool |= _grams(t)
        cited_norm += _gnorm(t)
    low: List[Dict[str, Any]] = []
    n_disclaimer = 0
    for s in sents:
        if g.get("exclude_disclaimer", True) and any(p in s for p in _G_DISCLAIMER):
            n_disclaimer += 1
            continue
        sg = _grams(s)
        ratio = round(len(sg & cited_pool) / len(sg), 3) if sg and cited_pool else 0.0
        if ratio < thr and _G_RISK_PAT.search(s):
            low.append({"text": s, "cited_support": ratio, "reason": "low_cited_support"})
    low = low[: int(g.get("max_flagged_sentences", 5))]
    unsup: List[str] = []
    ooc: List[str] = []
    if g.get("entity_suffix_check", True):
        corpus = _corpus_norm() if g.get("corpus_scope_check", True) else ""
        for _kind, e in _g_entities(answer):
            if e in cited_norm:
                continue
            (unsup if (corpus and e in corpus) else ooc).append(e)
        cap = int(g.get("max_flagged_entities", 8))
        unsup = sorted(set(unsup))[:cap]
        ooc = sorted(set(ooc))[:cap]
    return _done({
        "status": "warn" if (low or unsup or ooc) else "pass",
        "n_sentences": len(sents),
        "low_support_sentences": low,
        "unsupported_entities": unsup,
        "out_of_corpus_entities": ooc,
        "excluded": {"disclaimer": n_disclaimer, "short": n_short},
    })


def _check_grounding(state: QAState, c: Dict[str, Any]) -> Dict[str, Any]:
    """S4 越界标注（档 1）：只读 final/evidences，纯本地规则，零 LLM。

    输入只读 state.final / state.evidences / state.short_circuit；
    不重新检索、不重新生成；结果只进 state.review["grounding"]。
    """
    g = dict(GROUNDING_DEFAULTS)
    g.update(c.get("grounding") or {})
    cited: List[str] = []
    for e in (state.evidences or []):
        cited.append(str(e.get("text") or "") if isinstance(e, dict) else str(e or ""))
    head = (state.final or "")[: int(c.get("refusal_head_chars", 80))]
    refused = bool(_hits(head, c.get("honest_refusal_patterns") or []))
    return _grounding_core(state.final or "", cited,
                           bool(state.short_circuit), refused, g)


def _confidence(state: QAState, checks: Dict[str, Any], c: Dict[str, Any]) -> Tuple[float, Dict[str, float]]:
    """可解释的扣分制 confidence：每一项扣分都能在 score_breakdown 里复核。"""
    if state.short_circuit:
        v = round(float(c["short_circuit_confidence"]), 3)
        return v, {"short_circuit_fixed": v}
    score = float(c["base_score"])
    bd: Dict[str, float] = {"base": score}
    for name, ck in checks.items():
        st = ck.get("status")
        if st == "warn":
            d = float(c["warn_penalty"])
            score -= d
            bd["warn:" + name] = -d
        elif st == "fail":
            d = float(c["fail_penalty"])
            score -= d
            bd["fail:" + name] = -d
    if not state.evidences:
        d = float(c["no_evidence_penalty"])
        score -= d
        bd["no_evidence"] = -d
    if (state.retrieval_meta or {}).get("threshold_relaxed"):
        d = float(c["relaxed_penalty"])
        score -= d
        bd["threshold_relaxed"] = -d
    ir = state.intent_result
    if ir is not None and float(ir.confidence) < 0.5:
        d = float(c["warn_penalty"])
        score -= d
        bd["low_intent_confidence"] = -d
    v = round(max(0.0, min(1.0, score)), 3)
    return v, bd


def _verdict(state: QAState, checks: Dict[str, Any], confidence: float, c: Dict[str, Any]) -> str:
    if state.short_circuit:
        return "skipped"
    hard = any(checks[k]["status"] == "fail" for k in ("logic_consistency", "medical_compliance"))
    soft = checks["factual_support"]["status"] == "fail"
    if hard:
        return "reject"
    if soft:
        return "revise"
    if confidence < float(c["pass_threshold"]):
        return "flagged"
    return "pass"


def review_agent(state: QAState, retries: int = 0,
                 history: Optional[List[Dict[str, Any]]] = None) -> QAState:
    """④ 审核：三类检查 → verdict / confidence / caveat，写入 QAState。

    纯函数 fn(state)->state；不调大模型、不改回答文本。任何内部异常都降级
    为 verdict=error 且 confidence=None，保证 /qa 永不 500。
    """
    t0 = time.time()
    grounding = None
    try:
        c = get_review_settings()
        # S4 越界标注（档 1）：独立开关，结果只进 review["grounding"]，
        # 绝不进 checks/warnings/score_breakdown、不动 verdict/confidence/final。
        g_cfg = dict(GROUNDING_DEFAULTS)
        g_cfg.update(c.get("grounding") or {})
        if g_cfg.get("enabled"):
            try:
                grounding = _check_grounding(state, c)
            except Exception as ge:  # noqa: BLE001 —— 标注层故障不影响审核与回答
                grounding = {"version": 1, "enabled": True, "status": "error",
                             "error": "%s: %s" % (type(ge).__name__, ge)}
        if not c.get("enabled", True):
            state.review = {"version": REVIEW_VERSION, "verdict": "disabled",
                            "confidence": None, "checks": {}, "retries": retries,
                            "retry_history": history or [], "caveat": None,
                            "llm_judge": False}
            if grounding is not None:
                state.review["grounding"] = grounding
            state.confidence = None
            state.step("⑤ 审核：配置已关闭（review.enabled=false），confidence 保持 None。")
            return state

        checks = {
            "factual_support": _check_factual(state, c),
            "logic_consistency": _check_logic(state, c),
            "medical_compliance": _check_medical(state, c),
        }
        confidence, bd = _confidence(state, checks, c)
        verdict = _verdict(state, checks, confidence, c)
        warnings = [ck["detail"] for ck in checks.values() if ck.get("status") in ("warn", "fail")]
        caveat = str(c["caveat"]) if verdict in ("flagged", "revise", "reject") else None

        state.review = {
            "version": REVIEW_VERSION,
            "trace_id": state.trace_id,
            "verdict": verdict,
            "confidence": confidence,
            "checks": checks,
            "check_labels": CHECK_LABELS,
            "warnings": warnings,
            "caveat": caveat,
            "retries": retries,
            "retry_history": list(history or []),
            "score_breakdown": bd,
            "short_circuit": bool(state.short_circuit),
            "elapsed_s": round(time.time() - t0, 4),
            "llm_judge": bool((c.get("llm_judge") or {}).get("enabled", False)),
        }
        if grounding is not None:
            state.review["grounding"] = grounding
        state.confidence = confidence
        state.step(
            "⑤ 审核（ReviewAgent / S4）：事实=%s、逻辑=%s、规范=%s → %s，"
            "confidence=%.3f%s；回答文本未改写。"
            % (checks["factual_support"]["status"], checks["logic_consistency"]["status"],
               checks["medical_compliance"]["status"], verdict, confidence,
               "，需回环重检索" if verdict == "revise" else "")
        )
        return state
    except Exception as e:
        state.review = {
            "version": REVIEW_VERSION, "verdict": "error", "confidence": None,
            "checks": {}, "warnings": [], "caveat": None,
            "retries": retries, "retry_history": list(history or []),
            "error": "%s: %s" % (type(e).__name__, e),
            "llm_judge": False,
        }
        if grounding is not None:
            state.review["grounding"] = grounding
        state.confidence = None
        state.step("⑤ 审核：内部异常，降级为「审核不可用」，不影响回答与检索。")
        return state
