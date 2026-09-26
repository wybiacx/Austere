from __future__ import annotations

from dataclasses import dataclass, field

from austere.core.llm.messages import LLMMessage, LLMToolSchema


@dataclass
class TruncationReport:
    original_tokens: int = 0
    final_tokens: int = 0
    overflow_tokens: int = 0
    strategy: str = ""
    # build 实际采用的 clamped usage 校准系数;None = 本次 build 无锚点。
    calibration_ratio: float | None = None


@dataclass(frozen=True)
class ContextUsageSnapshot:
    estimated_tokens: int = 0
    calibrated_tokens: int | None = None
    overflow_tokens: int = 0
    calibration_ratio: float | None = None
    estimator_version: int = 0
    model_source: str = ""

    @classmethod
    def from_window(cls, window: ContextWindow) -> ContextUsageSnapshot:
        report = window.truncation_report
        return cls(
            estimated_tokens=window.estimated_tokens,
            calibrated_tokens=window.calibrated_tokens,
            overflow_tokens=report.overflow_tokens if report is not None else 0,
            calibration_ratio=report.calibration_ratio if report is not None else None,
            estimator_version=window.estimator_version,
            model_source=window.model_source,
        )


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
