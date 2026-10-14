"""Core names a frontend may use.

``austere.tui`` imports core names only from this module (enforced by
``tests/integration/test_layer_boundaries.py``). These are re-exports, not
copies: the types stay owned by core. Add a name here before a frontend uses
it, so the frontend's reach into core stays visible in one place.

Kept separate from ``events``/``interactions``/``views`` so headless callers
importing those protocol modules do not load the tool modules below.
"""

from __future__ import annotations

from austere.core.llm.attachment_limits import MAX_IMAGE_ATTACHMENT_BYTES
from austere.core.runtime.event import Event, EventKind
from austere.core.tools.contracts.approval import ToolApprovalResult
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.preview import ToolPreview
from austere.core.tools.contracts.provider import RiskReason, RiskResolution
from austere.core.tools.contracts.safety import SafetyReviewResult, SafetyVerdict
from austere.core.tools.flow.policy import ApprovalMode, PolicySet, approval_mode_label
from austere.core.tools.implementations.plan_mode import EXIT_PLAN_MODE_TOOL, PLAN_URI_PREFIX
from austere.core.tools.implementations.shell.bash_prefix_approval import (
    BASH_APPROVAL_CANCEL_REASON,
    derive_bash_approval_pattern,
)
from austere.core.tools.implementations.subagent import (
    SUBAGENT_TOOL_CALL_MARKER,
    SUBAGENT_TOOL_NAME,
    TASK_BRIEF_LIMIT,
)
from austere.core.tools.implementations.tasks import TASK_TOOL_NAMES
from austere.core.tools.implementations.user_question import (
    AskUserQuestionResult,
    build_question_answer,
    normalize_ask_user_question_arguments,
)

__all__ = [
    # Runtime events
    "Event",
    "EventKind",
    # Tool approval and safety review
    "ApprovalMode",
    "PolicySet",
    "RiskReason",
    "RiskResolution",
    "SafetyReviewResult",
    "SafetyVerdict",
    "ToolApprovalResult",
    "ToolInvocation",
    "ToolPreview",
    "approval_mode_label",
    # Tool-specific constants and helpers
    "BASH_APPROVAL_CANCEL_REASON",
    "EXIT_PLAN_MODE_TOOL",
    "PLAN_URI_PREFIX",
    "SUBAGENT_TOOL_CALL_MARKER",
    "SUBAGENT_TOOL_NAME",
    "TASK_BRIEF_LIMIT",
    "TASK_TOOL_NAMES",
    "AskUserQuestionResult",
    "build_question_answer",
    "derive_bash_approval_pattern",
    "normalize_ask_user_question_arguments",
    # Attachments
    "MAX_IMAGE_ATTACHMENT_BYTES",
]
