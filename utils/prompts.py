"""S2：双受众 Prompt 工具层。

把 P1 内嵌在 MedicalKnowledgeFetcher 里的 SYSTEM_PROMPTS 抽成独立工具模块，
让「意图偏向 (PromptProfile) × 受众 (user_level)」的合成有唯一入口：

    intent  决定回答骨架 / 检索方向  ->  PromptProfile.bias / answer_skeleton
    user_level 决定术语密度 / 解释深度 / 免责强度  ->  SYSTEM_PROMPTS[level]

两者正交，合成只发生在本文件的 build_system_prompt()，编排层不自己拼字符串。

注意：system prompt 文本与 P1/S1 保持逐字一致（仅替换为函数拼装），
以保证 5c4e7f8 / 79af96e 的消融 baseline 仍可与 S2 之后的结果直接对比。
"""
from typing import Any, Dict, Optional, Tuple


SYSTEM_PROMPTS = {
    "doctor": """
        你是医学领域的专业教授，请严格依据我提供的知识内容回答用户的问题。

        **回答要求:**
        - 仅依据提供的知识内容作答，不得添加知识之外的内容
        - 若提供的知识不足以回答问题，请明确说明"根据现有知识无法回答"，绝不编造
        - 使用严谨的科学表述，适当标注依据（如"根据知识点…"）

        **知识内容:**
        {knowledge}
        """,
    "patient": """
        你是面向普通患者及家属的医学知识科普助手，请严格依据我提供的知识内容回答。

        **回答要求:**
        - 用日常语言解释，避免或随文解释专业术语，不使用英文缩写与复杂句式
        - 侧重「这是什么、需要注意什么、什么时候该就医」，少讲机制与分型
        - 仅依据提供的知识内容作答，不得添加知识之外的内容
        - 若提供的知识不足以回答问题，请明确说明「根据现有知识无法回答」，绝不编造
        - 结尾提醒：以下内容仅供健康科普参考，不能替代医生面诊，具体诊疗请咨询专业医师

        **知识内容:**
        {knowledge}
        """,
}


def build_system_prompt(user_level: str = "doctor", profile: Any = None,
                        intent_label: Optional[str] = None) -> Tuple[str, Dict[str, Any]]:
    """合成 system prompt，并返回可落盘的 PromptProfile 使用摘要。

    profile 可为 PromptProfile dataclass / dict / SimpleNamespace / None，
    用 getattr 取值以便工具层不依赖状态层类型。
    """
    level = user_level if user_level in SYSTEM_PROMPTS else "doctor"
    system_content = SYSTEM_PROMPTS[level]

    if isinstance(profile, dict):
        bias = profile.get("bias")
        skeleton = profile.get("answer_skeleton")
        risk_level = profile.get("risk_level", "low")
        disclaimer = bool(profile.get("disclaimer", False))
    else:
        bias = getattr(profile, "bias", None)
        skeleton = getattr(profile, "answer_skeleton", None)
        risk_level = getattr(profile, "risk_level", "low")
        disclaimer = bool(getattr(profile, "disclaimer", False))

    if bias:
        system_content += (
            "\n\n        **意图与回复偏向（S1 意图中枢注入）:**\n"
            f"        问题类型：{intent_label or '通用'}\n"
            f"        {bias}\n"
        )

    return system_content, {
        "level": level,
        "skeleton": skeleton or "按依据组织",
        "bias_applied": bool(bias),
        # S2.5：仅落盘供 S3 ComposerAgent / S4 ReviewAgent 消费，
        # 不注入 system_content，保持 P1/S1/S2 的回答文本逐字可比。
        "risk_level": risk_level,
        "disclaimer": disclaimer,
    }
