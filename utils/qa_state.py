"""QAState：多智能体协同的共享状态对象（S1 意图中枢引入）。

设计依据：飞书知识库 11.14《架构设计评审——多智能体协同与意图中枢》§4。
约定：每个 Agent 是纯函数 fn(state) -> state，逐步写入 QAState；
写入序列（reasoning_trace）本身即「可审计轨迹」，对应 1030 组会要求的
「思维链要保留」——不是让模型自由写一段思考，而是可落盘、可回放、可评测。

实现选择：用标准库 dataclass 而非 pydantic。
  ① 进程内状态对象，无需字段校验；
  ② 服务器系统 python3 无 pydantic，conda med 环境里的 pydantic 版本与
     FastAPI 耦合，dataclass 可完全避开版本差异。
"""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
import uuid


def new_trace_id() -> str:
    """单次请求内的轨迹 id；是否跨会话持久化留待 S6 评测阶段决定。"""
    return "s1-" + uuid.uuid4().hex[:12]


@dataclass
class IntentResult:
    intent: str
    confidence: float
    method: str                       # rule / llm / fallback
    matched: Optional[str] = None     # 命中的规则关键词
    risk_flag: bool = False           # 治疗用药 / 禁忌类高风险标志
    note: str = ""                    # 分类依据，写入 reasoning_trace


@dataclass
class RetrievalPlan:
    focus: str                        # entity / knowledge / relation / none
    top_k: int                        # S1 生效：返回依据条数
    rerank_threshold: Optional[float] = None   # S2 生效
    expand_graph: bool = True         # S2 生效：关系扩展策略
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "focus": self.focus,
            "top_k": self.top_k,
            "rerank_threshold": self.rerank_threshold,
            "expand_graph": self.expand_graph,
        }


@dataclass
class PromptProfile:
    answer_skeleton: str              # 回答骨架（配置里的 reply_style）
    bias: str                         # 注入 system prompt 的偏向指令
    risk_level: str = "low"           # S2.5 配置化：low / medium / high / none
    disclaimer: bool = False          # S2.5 配置化：S3/S4 消费，暂不注入 prompt


@dataclass
class Route:
    label: str
    plan: RetrievalPlan
    profile: PromptProfile
    short_circuit: bool = False
    risk_flag: bool = False


@dataclass
class QAState:
    # ---- 输入 ----
    question: str
    user_level: str = "doctor"
    trace_id: str = field(default_factory=new_trace_id)

    # ---- ① 意图中枢（S1）----
    intent_result: Optional[IntentResult] = None
    intent_label: str = ""
    plan: Optional[RetrievalPlan] = None
    profile: Optional[PromptProfile] = None
    intent_s: float = 0.0

    # ---- ② 检索（S2 全面接管）----
    evidences: List[str] = field(default_factory=list)
    retrieval_s: float = 0.0
    retrieval_meta: Dict[str, Any] = field(default_factory=dict)  # S2：实际生效的检索策略
    prompt_profile: Dict[str, Any] = field(default_factory=dict)  # S2：合成的受众 / 偏向摘要

    # ---- ③ 组织（S3）----
    draft: str = ""
    generation_s: float = 0.0
    reasoning_chain: Dict[str, Any] = field(default_factory=dict)  # S3：证据 → 推论 → 结论

    # ---- ⑤ 审核（S4 已接入）----
    review: Optional[Dict[str, Any]] = None
    confidence: Optional[float] = None   # P1 冻结字段，S4 起由 ReviewAgent 填充

    # ---- 输出 ----
    final: str = ""
    reasoning_trace: List[str] = field(default_factory=list)
    short_circuit: bool = False
    traceability: Optional[Any] = None   # S5 节点级溯源

    @property
    def intent(self) -> str:
        return self.intent_result.intent if self.intent_result else "unknown"

    @property
    def reasoning(self) -> str:
        """单行拼接，前端 QAPage.vue 的 {{ m.reasoning }} 可直接插值展示。"""
        return " ".join(t for t in self.reasoning_trace if t)

    def step(self, text: str) -> None:
        """记录一个 Agent 的状态写入 —— 这就是 CoT 的一个节点。"""
        self.reasoning_trace.append(text)

    def to_log_fields(self) -> Dict[str, Any]:
        """S1 起追加到 qa_log.jsonl 的字段（S2 / S3 / S4 逐阶段扩充）。

        P1 冻结的 13 个键语义不变：intent（S1）与 confidence（S4）在此由
        None 变成真值；traceability 仍留给 S5 节点溯源，S4 不侵占。
        """
        r = self.intent_result
        return {
            "trace_id": self.trace_id,
            "intent": self.intent if r else None,
            "intent_label": self.intent_label or None,
            "intent_method": r.method if r else None,
            "intent_confidence": round(r.confidence, 3) if r else None,
            "intent_s": round(self.intent_s, 3),
            "retrieval_plan": self.plan.to_dict() if self.plan else None,
            "short_circuit": self.short_circuit,
            # ---- S2：检索策略与 Prompt 合成的可观测快照 ----
            "retrieval_meta": self.retrieval_meta or None,
            "prompt_profile": self.prompt_profile or None,
            # ---- S3：结构化 CoT（可展示 / 可落盘 / 可回放）----
            "reasoning_chain": self.reasoning_chain or None,
            # ---- S4：审核闭环（confidence 为 P1 冻结字段，此处覆盖为真值）----
            "confidence": self.confidence,
            "review": self.review or None,
        }
