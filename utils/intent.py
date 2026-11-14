"""IntentAgent：意图中枢（S1）。

1030 组会意见 ④：意图判断实际上是问题的分类，意图决定检索方向和回复偏向，
是关注重点。架构上把它放在**流程第一个节点、唯一决策点**（评审稿 §3①），
其余节点都是执行器。

实现：规则优先（零延迟、可解释）→ 未命中时用本地 qwen2.5 做 few-shot
严格 JSON 分类 → 任何异常降级为 general 通用路径。首版不训练分类器。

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
from typing import Dict, Optional

from .qa_state import IntentResult, PromptProfile, RetrievalPlan, Route


OLLAMA_URL = "http://127.0.0.1:11434/api/generate"
INTENT_MODEL = "qwen2.5"
LLM_TIMEOUT = 25
SHORT_CIRCUIT_MIN_CONFIDENCE = 0.70
LLM_MIN_CONFIDENCE = 0.50          # LLM 分类置信度低于此值 → 降级 general


# ---------------------------------------------------------------------------
# 9 类意图路由表（评审稿 §4）+ 1 个降级专用路由
#   plan   —— 检索方向。S1 只让 top_k 生效；focus / rerank_threshold /
#             expand_graph 由 S2 RetrievalAgent 全面接管。
#   profile—— 回复偏向，S1 即注入 system prompt。
# ---------------------------------------------------------------------------
ROUTES: Dict[str, Route] = {
    "definition": Route(
        label="定义/概念",
        plan=RetrievalPlan(focus="entity", top_k=3, note="实体节点 + 类型 + 描述"),
        profile=PromptProfile(
            answer_skeleton="定义 → 要点",
            bias="先给出明确定义，再分点列出核心要点；不要展开机制或治疗方案。",
        ),
    ),
    "etiology": Route(
        label="病因/机制",
        plan=RetrievalPlan(focus="relation", top_k=4, note="关系扩展 cause / risk"),
        profile=PromptProfile(
            answer_skeleton="机制链 + 证据等级",
            bias="按因果链条组织（诱因 → 机制 → 结果），区分已明确因素与可能因素，不把相关性说成因果。",
        ),
    ),
    "symptom": Route(
        label="症状/表现",
        plan=RetrievalPlan(focus="knowledge", top_k=4, note="实体 → 相关知识点"),
        profile=PromptProfile(
            answer_skeleton="列表 + 鉴别提醒",
            bias="以条目列出主要表现，并提醒症状不特异、需结合检查由医生判断。",
        ),
    ),
    "diagnosis": Route(
        label="诊断/检查",
        plan=RetrievalPlan(focus="knowledge", top_k=4, note="知识点优先"),
        profile=PromptProfile(
            answer_skeleton="适应证 + 局限",
            bias="说明各检查的适用情形与局限，强调结果需由医生结合临床解读。",
        ),
    ),
    "treatment": Route(
        label="治疗/用药",
        plan=RetrievalPlan(focus="relation", top_k=5, rerank_threshold=0.5,
                           note="关系扩展 drug / therapy；阈值 S2 启用"),
        profile=PromptProfile(
            answer_skeleton="方案 + 禁忌 + 遵医嘱",
            bias="按治疗类别组织，必须同时提示禁忌与注意事项，并强调具体用药需遵医嘱、不可自行调整。",
        ),
        risk_flag=True,
    ),
    "prognosis": Route(
        label="预后/并发症",
        plan=RetrievalPlan(focus="relation", top_k=4, note="关系扩展"),
        profile=PromptProfile(
            answer_skeleton="时间线 + 不确定性",
            bias="按时间线或分层说明，明确个体差异与不确定性，避免给出绝对化的生存预测。",
        ),
    ),
    "contraindication": Route(
        label="禁忌/相互作用",
        plan=RetrievalPlan(focus="relation", top_k=5, rerank_threshold=0.5,
                           note="关系扩展，高风险标志"),
        profile=PromptProfile(
            answer_skeleton="强制免责 + 建议就医",
            bias="这是高风险问题：明确列出禁忌或相互作用，结尾必须强调仅供参考、用药前务必咨询医生或药师。",
        ),
        risk_flag=True,
    ),
    "education": Route(
        label="健康科普",
        plan=RetrievalPlan(focus="knowledge", top_k=3, note="知识点 + 通俗改写"),
        profile=PromptProfile(
            answer_skeleton="通俗 + 生活建议",
            bias="用通俗语言给出可操作的日常建议，区分一般人群与特殊人群，不作诊断。",
        ),
    ),
    "out_of_scope": Route(
        label="非医学/超范围",
        plan=RetrievalPlan(focus="none", top_k=0, expand_graph=False, note="短路，不检索"),
        profile=PromptProfile(answer_skeleton="固定应答 / 明确拒答", bias=""),
        short_circuit=True,
    ),
    # 降级专用，不属于 9 类意图体系：分类链路异常时走默认检索路径，绝不短路
    "general": Route(
        label="通用医学咨询（降级）",
        plan=RetrievalPlan(focus="entity", top_k=3, note="默认路径"),
        profile=PromptProfile(
            answer_skeleton="按依据组织",
            bias="依据所提供知识分点作答，若依据不足请明确说明无法回答。",
        ),
    ),
}


OUT_OF_SCOPE_REPLY = (
    "我是医学知识问答助手，专注于依据医学知识图谱回答疾病定义、病因机制、症状表现、"
    "诊断检查、治疗用药、预后并发症、禁忌相互作用与健康科普等问题。\n\n"
    "您这次的问题不属于医学知识范围，因此我没有进行检索，也不会据此作答。"
    "请提出具体的医学问题，例如「糖尿病的典型症状有哪些」或「某药物有哪些禁忌」。\n\n"
    "（本回答由 S1 意图中枢直接给出，未调用知识检索与大模型。）"
)


# ---------------------------------------------------------------------------
# 规则层：按优先级排列（高风险类在前），命中即定，不调用 LLM
# ---------------------------------------------------------------------------
_RULES = [
    ("contraindication", ["禁忌", "相互作用", "不能吃", "不能同时", "慎用", "副作用",
                          "不良反应", "配伍", "过敏", "孕妇能吃", "哺乳", "有没有害"]),
    ("treatment", ["怎么治", "如何治", "治疗", "用药", "吃什么药", "服用", "剂量",
                   "疗法", "手术", "能治好吗", "根治", "该吃什么"]),
    ("diagnosis", ["诊断", "检查", "化验", "指标", "确诊", "筛查", "影像", "b超",
                   "ct", "拍片", "怎么查", "诊断标准"]),
    ("prognosis", ["预后", "并发症", "能活多久", "复发", "恶化", "后遗症", "死亡率",
                   "生存期", "会发展成"]),
    ("etiology", ["病因", "原因", "为什么", "怎么引起", "机制", "发病", "危险因素",
                  "诱因", "是怎么得", "怎么导致"]),
    ("symptom", ["症状", "临床表现", "有哪些表现", "征兆", "早期信号", "身体会"]),
    ("definition", ["是什么", "什么是", "定义", "概念", "什么叫", "是什么意思", "指的是"]),
    ("education", ["预防", "怎么预防", "保养", "注意什么", "饮食", "运动", "日常",
                   "保健", "生活习惯", "怎么调理"]),
]

# 含医学主题信号时，短路规则一律让路（宁可不短路，也不误拒医学问题）
_MEDICAL_HINT_RE = re.compile(
    r"病|药|症|治疗|检查|诊断|健康|医|癌|炎|糖|血压|手术|剂|疫苗|感染|孕|禁忌"
)

_OUT_OF_SCOPE_RES = [
    re.compile(r"^(你好|您好|hi|hello|嗨|哈喽|早上好|下午好|晚上好|谢谢|多谢|感谢|"
               r"再见|拜拜|在吗|在不在)$"),
    re.compile(r"^(你是谁|你叫什么|你叫什么名字|你是做什么的|你能做什么|你会什么|"
               r"你有什么功能|你的功能是什么|帮助|help|怎么用|如何使用|"
               r"介绍下你自己|介绍一下你自己)$"),
    re.compile(r"(介绍|说一说|说说|讲讲|介绍下).{0,8}(你的|自己|功能|能做什么|能力|用途)"),
    re.compile(r"(讲个?笑话|写首诗|写一首诗|写代码|帮我翻译|今天天气|天气怎么样|"
               r"股票|讲个故事|唱首歌|算一下)"),
]


_LLM_PROMPT = """你是医学知识问答系统的意图分类器。把用户问题归入且仅归入以下类别之一：
- definition 定义/概念
- etiology 病因/发病机制
- symptom 症状/临床表现
- diagnosis 诊断/检查
- treatment 治疗/用药
- prognosis 预后/并发症
- contraindication 禁忌/相互作用/不良反应
- education 健康科普/预防/日常保健
- out_of_scope 非医学问题（闲聊、问候、询问系统功能、写作/代码/天气/翻译等）

规则：只有与疾病、症状、药物、检查、治疗、健康相关的问题才归入前 8 类；
拿不准时归入最接近的前 8 类，不要轻易判 out_of_scope。

只输出一个 JSON 对象，不要解释、不要 Markdown：
{"intent": "英文类别", "confidence": 0.0, "reason": "不超过20字的依据"}

示例：
问题：高血压是什么 → {"intent":"definition","confidence":0.95,"reason":"询问定义"}
问题：这个药孕妇能吃吗 → {"intent":"contraindication","confidence":0.92,"reason":"禁忌人群"}
问题：介绍一下你的功能 → {"intent":"out_of_scope","confidence":0.97,"reason":"系统自指"}

用户问题：{q}
JSON："""


def _rule_classify(question: str) -> Optional[IntentResult]:
    """规则分类；返回 None 表示规则未命中，交给 LLM 兜底。"""
    q = question.strip().lower()
    q_norm = re.sub(r"[\s，。！？、,.!?~：:；;（）()「」\"']", "", q)
    if not q_norm:
        return IntentResult("out_of_scope", 0.95, "rule", note="空问题")

    if not _MEDICAL_HINT_RE.search(q_norm):
        for pat in _OUT_OF_SCOPE_RES:
            if pat.search(q_norm):
                return IntentResult(
                    "out_of_scope", 0.95, "rule", matched=pat.pattern[:40],
                    note="规则命中：非医学 / 闲聊 / 系统自指",
                )

    for intent, kws in _RULES:
        for kw in kws:
            if kw in q_norm:
                return IntentResult(
                    intent, 0.88, "rule", matched=kw,
                    risk_flag=ROUTES[intent].risk_flag,
                    note=f"规则命中关键词「{kw}」→ {ROUTES[intent].label}",
                )
    return None


def _llm_classify(question: str) -> IntentResult:
    """few-shot 严格 JSON 兜底。任何异常由 classify_intent 统一降级。"""
    prompt = _LLM_PROMPT.replace("{q}", question)
    body = json.dumps({
        "model": INTENT_MODEL,
        "prompt": prompt,
        "format": "json",
        "stream": False,
        "options": {"temperature": 0},
    }, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        OLLAMA_URL, data=body,
        headers={"Content-Type": "application/json"}, method="POST",
    )
    with urllib.request.urlopen(req, timeout=LLM_TIMEOUT) as resp:
        raw = resp.read().decode("utf-8")
    text = json.loads(raw).get("response", "")
    m = re.search(r"\{[^{}]*\}", text, re.S)
    if not m:
        raise ValueError("LLM 未返回 JSON 对象")
    d = json.loads(m.group(0))
    intent = str(d.get("intent", "")).strip()
    if intent not in ROUTES:
        raise ValueError(f"LLM 返回未知意图: {intent}")
    conf = float(d.get("confidence", 0.5))
    conf = max(0.0, min(1.0, conf))
    return IntentResult(
        intent=intent, confidence=conf, method="llm",
        risk_flag=ROUTES[intent].risk_flag,
        note=f"LLM 分类 → {ROUTES[intent].label}：{str(d.get('reason', ''))[:30]}",
    )


def classify_intent(question: str) -> IntentResult:
    """意图中枢总入口：规则 → LLM → 降级。绝不抛异常、绝不阻断 /qa。"""
    try:
        r = _rule_classify(question)
        if r is not None:
            return r
        r = _llm_classify(question)
        if r.confidence < LLM_MIN_CONFIDENCE:
            # 11.15 实测：9 类覆盖不到的问题（如药代动力学「半衰期」）会被
            # LLM 硬塞进最接近的一类且置信度极低。与其让低置信度结果驱动
            # 检索策略与免责偏向，不如退回通用路径，并把原判留在 note 里
            # 供后续评测分析。
            return IntentResult(
                intent="general", confidence=r.confidence, method="fallback",
                note=f"LLM 置信度 {r.confidence:.2f} < {LLM_MIN_CONFIDENCE}，"
                     f"放弃原判「{r.intent}」，降级为通用检索路径",
            )
        return r
    except Exception as e:
        return IntentResult(
            intent="general", confidence=0.30, method="fallback",
            note=f"意图分类降级（{type(e).__name__}）：走通用检索路径，不短路",
        )


def get_route(intent: str) -> Route:
    return ROUTES.get(intent, ROUTES["general"])


def should_short_circuit(result: IntentResult) -> bool:
    """双重保险：低置信度的 out_of_scope 不短路，避免误拒医学问题。"""
    return result.intent == "out_of_scope" and result.confidence >= SHORT_CIRCUIT_MIN_CONFIDENCE
