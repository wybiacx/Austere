from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from austere.core.llm.messages import LLMMessage, LLMToolSchema

if TYPE_CHECKING:
    from austere.core.context.eviction import EvictionRecord


@dataclass
class TruncationReport:
    original_tokens: int = 0
    final_tokens: int = 0
    overflow_tokens: int = 0
    strategy: str = ""
    # build 实际采用的 clamped usage 校准系数;None = 本次 build 无锚点。
    calibration_ratio: float | None = None
    # 撞线时 builder 的工具结果淘汰试算建议(build 期瞬态,不序列化;
    # durable 记录是 gate/engine 落进 history 的 EVICTION 标记)。
    # overflow_tokens 已按试算淘汰后的总数计。
    eviction_suggestion: EvictionRecord | None = None


@dataclass
class ContextWindow:
    llm_messages: list[LLMMessage] = field(default_factory=list)
    llm_tools: list[LLMToolSchema] | None = None
    # 本地 tokenizer 口径的估算。持久化到 step 后它是下一次校准 ratio 的
    # 分母,绝不能写入校准值——那会让 ratio 自反馈复利。
    estimated_tokens: int = 0
    # 产出 estimated_tokens 的计数口径版本(TOKEN_ESTIMATOR_VERSION);0 =
    # 未知/旧快照/无计数器。锚点选步据此拒绝跨口径的分母。
    estimator_version: int = 0
    # usage 锚定校准后的估算(provider 口径),None = 无锚点。
    calibrated_tokens: int | None = None
    truncation_report: TruncationReport | None = None
    # Request provenance, never a persisted selection to restore on resume.
    model_source: str = ""
