from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from austere.core.context.history_metadata import HostContext as HostContext
from austere.core.persistence.rollback_operation import RollbackRecoveryInfo as RollbackRecoveryInfo

TurnStatus = Literal["completed", "paused", "stopped", "error"]
FinishReason = Literal[
    "final_answer",
    "graph_completed",
    "user_stop",
    "timeout",
    "approval_denied",
    "approval_canceled",
    "question_unanswered",
    "step_limit",
    "awaiting_input",
    "paused",
    "stream_interrupted",
    "execution_error",
    "consumer_closed",
    "client_closed",
    "event_buffer_overflow",
    "interaction_error",
]


@dataclass(frozen=True)
class SDKUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cache_hit_tokens: int = 0
    cache_miss_tokens: int = 0
    cache_write_tokens: int = 0


@dataclass(frozen=True)
class SDKArtifact:
    id: str
    name: str
    kind: str = "file"
    mime_type: str = ""
    uri: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SDKTermination:
    kind: str
    reason: str = ""
    canceled_by: str = ""


@dataclass(frozen=True)
class SDKFilesystemEffect:
    kind: str
    path: str = ""
    reason: str = ""


@dataclass(frozen=True)
class SDKToolCall:
    """A call's node_id identifies its processing node, or is empty before processing."""

    id: str
    name: str
    arguments: dict[str, Any]
    status: str = ""
    result_text: str = ""
    error: str | None = None
    node_id: str = ""
    invocation_id: str = ""
    termination: SDKTermination | None = None
    filesystem_effect: SDKFilesystemEffect | None = None
    # Tool step that processed the call, the step_id of its tool.* events; empty before processing.
    step_id: str = ""
    # result_text was cut for the model context; omitted counts the dropped characters, 0 when unknown.
    result_truncated: bool = False
    result_omitted_chars: int = 0


@dataclass(frozen=True)
class SDKMessage:
    role: Literal["user", "assistant"]
    content: str
    id: str = ""
    attachments: tuple[SDKArtifact, ...] = ()
    partial: bool = False
    # Host context sent with a user message; ``content`` excludes it.
    context: tuple[HostContext, ...] = ()
    # Calls this assistant message declared, in call order, with the results
    # recorded within the same projection; a call without one has status "".
    tool_calls: tuple[SDKToolCall, ...] = ()


@dataclass(frozen=True)
class SDKError:
    code: str
    message: str


@dataclass(frozen=True)
class TurnResult:
    answer: str
    run_id: str
    status: TurnStatus
    messages: list[SDKMessage]
    tool_calls: list[SDKToolCall]
    artifacts: list[SDKArtifact]
    usage: SDKUsage
    turn_id: str = ""
    finish_reason: FinishReason = "paused"
    duration_ms: int = 0
    can_resume: bool = False
    error: SDKError | None = None
    # Steer text accepted during this turn that never reached the model,
    # oldest first; the host sends it as a new message.
    returned_steers: tuple[str, ...] = ()


@dataclass(frozen=True)
class HistorySnapshot:
    run_id: str
    messages: list[SDKMessage]
    artifacts: list[SDKArtifact]
    usage: SDKUsage


@dataclass(frozen=True)
class RecoveryWarning:
    code: str
    message: str


@dataclass(frozen=True)
class SessionInfo:
    run_id: str
    state: Literal["waiting", "resumable", "done", "incomplete"]
    can_resume: bool
    warnings: tuple[RecoveryWarning, ...] = ()


@dataclass(frozen=True)
class SteerResult:
    """``accepted``: lands in the running turn; ``closed`` / ``no_turn``: send as a new message."""

    status: Literal["accepted", "closed", "no_turn"]
    steer_id: str = ""


BackgroundTaskKind = Literal["shell", "explore"]


@dataclass(frozen=True)
class BackgroundTask:
    """One still-running background task of the current run.

    ``description`` is the shell command or the explore task summary;
    ``detail`` is the shell explanation or the explorer's latest action.
    """

    kind: BackgroundTaskKind
    task_id: str
    description: str
    elapsed_seconds: float
    detail: str = ""


@dataclass(frozen=True)
class BackgroundKillResult:
    """``killed``: terminated now; ``terminating``: requested but not confirmed yet
    (explore only; the agent is told, the task stays listed, retry to confirm);
    ``already_finished``: ended on its own; ``not_found``: unknown here."""

    status: Literal["killed", "terminating", "already_finished", "not_found"]
    message: str = ""


@dataclass(frozen=True)
class ModelInfo:
    """One switchable model; pass ``provider`` / ``model`` to ``set_model``."""

    provider: str
    model: str
    model_name: str
    current: bool = False


@dataclass(frozen=True)
class ReasoningOptions:
    """Reasoning choices for one model; ``default`` is the model's configured setting."""

    provider: str
    model: str
    options: tuple[str, ...]
    selected: str = "default"
    default_reasoning: str = "default"
    # Native effort values outside ``options`` are also accepted.
    accepts_native: bool = False
    disabled_reason: str = ""


@dataclass(frozen=True)
class ModelSwitchResult:
    """``rejected`` leaves the current model unchanged; ``code`` says why."""

    status: Literal["changed", "unchanged", "rejected"]
    code: str
    provider: str
    model: str
    model_name: str
    reasoning: str
    warning: str = ""


TurnTrigger = Literal["message", "plan", "resume", "wake"]
ClientState = Literal[
    "not_started",
    "starting",
    "idle",
    "running",
    "awaiting_interaction",
    "recovery_required",
    "closed",
]


@dataclass(frozen=True)
class ClientStatus:
    """Live Client state; the last turn's outcome and resumability are separate fields."""

    state: ClientState
    run_id: str | None = None
    turn_id: str | None = None
    turn_trigger: TurnTrigger | None = None
    interaction: Literal["approval", "question"] | None = None
    interaction_tool_call_id: str = ""
    plan_mode: bool = False
    can_resume: bool = False
    # Idle with a notification that wake()/wake_stream() can deliver.
    wake_pending: bool = False
    last_status: TurnStatus | None = None
    last_finish_reason: FinishReason | None = None
    # Current model as set_model() names it, and the effective reasoning setting.
    provider: str | None = None
    model: str | None = None
    reasoning: str | None = None
