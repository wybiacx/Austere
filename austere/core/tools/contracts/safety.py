"""Approval-time LLM safety review verdict for shell command tools.

A `SafetyReviewResult` is the structured verdict an LLM reviewer produces for
an execution-tool command *before* the approval decision. Like `ToolPreview`,
it is a plain view-model: attached transiently to the enriched invocation for
the duration of the approval flow, rendered by frontends without reaching into
the runtime, and never serialized into snapshots.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class SafetyVerdict(StrEnum):
    SAFE = "safe"
    UNCERTAIN = "uncertain"
    DANGEROUS = "dangerous"


# Fixed vocabulary for the reviewer's risk categories. Categories are
# explanatory metadata only: they never change the verdict-to-action mapping,
# and unknown values are silently dropped at parse time (never `unavailable`).
SAFETY_CATEGORIES = frozenset(
    {
        "destructive_fs",
        "data_exfiltration",
        "obfuscated_payload",
        "privilege_escalation",
        "remote_code_execution",
        "vcs_history_rewrite",
        "system_config",
        "process_control",
        "other",
    }
)


@dataclass(frozen=True)
class SafetyReviewResult:
    # None when the review is unavailable (LLM failure/timeout/unparseable).
    verdict: SafetyVerdict | None
    reason: str = ""
    # Optional structured explanation: which risk categories apply (from
    # SAFETY_CATEGORIES) and the command fragment that triggered the verdict.
    # Best-effort — missing or malformed values degrade to empty, not to
    # `unavailable`.
    categories: tuple[str, ...] = field(default=())
    evidence: str = ""
    model: str = ""
    unavailable: bool = False
    unavailable_reason: str = ""
    # True when the reviewer only saw a truncated prefix of the command. A
    # truncated review can never yield SAFE — the reviewer clamps it to
    # UNCERTAIN mechanically, independent of the prompt.
    truncated: bool = False
