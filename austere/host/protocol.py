"""Austere Host protocol: the single source for message shapes, errors and versions.

JSON-RPC 2.0 over newline-delimited JSON. Requests and results are TypedDicts
so one definition drives parameter validation, contract tests and the
generated TypeScript types (``scripts/generate_host_protocol_ts.py``).

Deliberately no ``from __future__ import annotations``: TypedDict only sees
``NotRequired`` when annotations are evaluated at class creation. Cython
still defers these annotations, so validation resolves field qualifiers.
"""

import types
import typing
from dataclasses import dataclass
from typing import Any, Literal, NotRequired, TypedDict, Union

from austere.api import (
    BackgroundTaskKind,
    ClientConfig,
    ClientState,
    FinishReason,
    RiskLevel,
    TurnStatus,
    TurnTrigger,
)

PROTOCOL_VERSION = 1
JSONRPC_VERSION = "2.0"
# One message per line; inline images make lines large but must stay bounded.
MAX_MESSAGE_BYTES = 32 * 1024 * 1024

_CONFIG_HINTS = typing.get_type_hints(ClientConfig)
ToolMode = _CONFIG_HINTS["tool_mode"]
ApprovalSetting = _CONFIG_HINTS["approval"]
OnDenied = _CONFIG_HINTS["on_denied"]
RunStoreSetting = _CONFIG_HINTS["run_store"]
RiskName = Literal[tuple(level.value for level in RiskLevel)]  # type: ignore[valid-type]
InteractionKind = Literal["approval", "question", "plan_review", "host_tool"]
# Declared risk of a host tool; user_input belongs to the question protocol.
HostToolRisk = Literal["safe", "reads_fs", "manages_process", "writes_fs", "runs_code", "network", "dangerous"]
SessionRunState = Literal["waiting", "resumable", "done", "incomplete"]
RollbackPhase = Literal["prepared", "restoring", "committed", "abandoned"]
SteerStatus = Literal["accepted", "closed", "no_turn"]
KillStatus = Literal["killed", "terminating", "already_finished", "not_found"]
ModelSwitchStatus = Literal["changed", "unchanged", "rejected"]
TaskFinishReason = Literal["exited", "completed", "killed"]
TaskEndedBy = Literal["", "agent", "host"]
InteractionOutcome = Literal["answered", "canceled"]
InteractionEndReason = Literal["answered", "turn_ended", "session_closing", "timeout"]
# How the host is coping with unread output; see doc/host_protocol.md#host-backpressure.
OutputMode = Literal["normal", "trimming", "resync"]

ERROR_CODES: dict[str, int] = {
    "parse_error": -32700,
    "invalid_request": -32600,
    "method_not_found": -32601,
    "invalid_params": -32602,
    "internal_error": -32603,
    "busy": -32000,
    "session_not_open": -32001,
    "session_already_open": -32002,
    "session_mismatch": -32003,
    "session_closing": -32004,
    "state_error": -32005,
    "recovery_required": -32006,
    "configuration_error": -32007,
    "run_not_found": -32008,
    "persistence_error": -32009,
    "execution_error": -32010,
    "interaction_not_found": -32011,
    "interaction_resolved": -32012,
    "unsupported_protocol_version": -32013,
    "message_too_large": -32014,
}
ErrorReason = Literal[tuple(ERROR_CODES)]  # type: ignore[valid-type]


# --- shared value types ----------------------------------------------------


class ToolSelectionConfig(TypedDict):
    allow_names: NotRequired[list[str] | None]
    deny_names: NotRequired[list[str]]
    allow_risks: NotRequired[list[RiskName] | None]
    deny_risks: NotRequired[list[RiskName]]


class SessionConfig(TypedDict):
    """ClientConfig without read_settings; ``home`` is required to keep ~/.austere untouched."""

    home: str
    workspace: NotRequired[str | list[str]]
    provider: NotRequired[str]
    model: NotRequired[str]
    system_prompt: NotRequired[str]
    tool_mode: NotRequired[ToolMode]
    approval: NotRequired[ApprovalSetting]
    on_denied: NotRequired[OnDenied]
    auto_plan: NotRequired[bool]
    review_plans_in_auto: NotRequired[bool]
    max_steps: NotRequired[int]
    token_budget: NotRequired[int]
    compact_threshold: NotRequired[float]
    retry_delays: NotRequired[list[float]]
    minimal_env: NotRequired[bool]
    env_allow: NotRequired[list[str]]
    sandbox_writable: NotRequired[list[str]]
    mcp_config: NotRequired[str]
    tool_selection: NotRequired[ToolSelectionConfig]
    run_store: NotRequired[RunStoreSetting]
    run_store_path: NotRequired[str]
    memory_enabled: NotRequired[bool]
    memory_root: NotRequired[str]
    skills_dirs: NotRequired[list[str]]
    autosave: NotRequired[bool]
    env_file: NotRequired[str]
    llm_options: NotRequired[dict[str, Any]]
    settings_file: NotRequired[str]
    background_explore: NotRequired[bool]
    reminders: NotRequired[bool]
    time_reminder: NotRequired[bool]


class HostContextItem(TypedDict):
    label: str
    content: str
    ref: NotRequired[str]


class PathAttachment(TypedDict):
    path: str
    kind: NotRequired[Literal["image", "file"]]
    mime_type: NotRequired[str]


class InlineImageAttachment(TypedDict):
    data_base64: str
    mime_type: str
    name: NotRequired[str]


Attachment = PathAttachment | InlineImageAttachment


class Artifact(TypedDict):
    id: str
    name: str
    kind: str
    mime_type: str
    uri: str
    metadata: dict[str, Any]


class Usage(TypedDict):
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cache_hit_tokens: int
    cache_miss_tokens: int
    cache_write_tokens: int


class Termination(TypedDict):
    kind: str
    reason: str
    canceled_by: str


class FilesystemEffect(TypedDict):
    kind: str
    path: str
    reason: str


class ToolCall(TypedDict):
    id: str
    name: str
    arguments: dict[str, Any]
    status: str
    result_text: str
    error: str | None
    node_id: str
    invocation_id: str
    termination: Termination | None
    filesystem_effect: FilesystemEffect | None
    step_id: str
    result_truncated: bool
    result_omitted_chars: int


class Message(TypedDict):
    role: Literal["user", "assistant"]
    content: str
    id: str
    attachments: list[Artifact]
    partial: bool
    context: list[HostContextItem]
    tool_calls: list[ToolCall]


class TurnError(TypedDict):
    code: str
    message: str


class TurnResult(TypedDict):
    """SDK TurnResult without returned_steers (those arrive as steer.returned)."""

    answer: str
    run_id: str
    status: TurnStatus
    messages: list[Message]
    tool_calls: list[ToolCall]
    artifacts: list[Artifact]
    usage: Usage
    turn_id: str
    finish_reason: FinishReason
    duration_ms: int
    can_resume: bool
    error: TurnError | None


class RecoveryWarning(TypedDict):
    code: str
    message: str


class SessionInfo(TypedDict):
    run_id: str
    state: SessionRunState
    can_resume: bool
    warnings: list[RecoveryWarning]


class RecoveryInfo(TypedDict):
    operation_id: str
    checkpoint_id: str
    phase: RollbackPhase
    pending: bool
    restored_paths: list[str]
    pending_paths: list[str]
    errors: list[str]
    warnings: list[str]


class SessionState(TypedDict):
    session_id: str
    state: ClientState
    run_id: str | None
    turn_id: str | None
    turn_trigger: TurnTrigger | None
    interaction: InteractionKind | None
    interaction_id: str | None
    interaction_tool_call_id: str
    plan_mode: bool
    can_resume: bool
    wake_pending: bool
    auto_wake: bool
    auto_wake_suspended: bool
    last_status: TurnStatus | None
    last_finish_reason: FinishReason | None
    provider: str | None
    model: str | None
    reasoning: str | None
    output_backlog_bytes: int
    output_mode: OutputMode


class BackgroundTaskInfo(TypedDict):
    kind: BackgroundTaskKind
    task_id: str
    description: str
    elapsed_seconds: float
    detail: str


class ModelInfo(TypedDict):
    provider: str
    model: str
    model_name: str
    current: bool


class ReasoningOptions(TypedDict):
    provider: str
    model: str
    options: list[str]
    selected: str
    default_reasoning: str
    accepts_native: bool
    disabled_reason: str


class ModelSwitchResult(TypedDict):
    status: ModelSwitchStatus
    code: str
    provider: str
    model: str
    model_name: str
    reasoning: str
    warning: str


class ApprovalPreview(TypedDict):
    tool: str
    path: str
    kind: str
    diff: str
    content: str
    match_count: int
    expected: int
    truncated: bool
    error: str


class ApprovalRequestPayload(TypedDict):
    tool_name: str
    arguments: dict[str, Any]
    risk: str | None
    execution_sandboxed: bool | None
    preview: ApprovalPreview | None


class PlanReviewRequestPayload(TypedDict):
    plan: str
    path: str


class QuestionChoice(TypedDict):
    id: str
    label: str


class Question(TypedDict):
    id: str
    text: str
    choices: list[QuestionChoice]
    multiple: bool
    why: str


class QuestionRequestPayload(TypedDict):
    questions: list[Question]


class ApprovalResponse(TypedDict):
    action: Literal["approve", "deny", "cancel"]
    feedback: NotRequired[str]


class PlanReviewResponse(TypedDict):
    """``revise`` needs feedback and keeps planning; ``reject`` ends the turn."""

    action: Literal["approve", "revise", "reject"]
    feedback: NotRequired[str]


class QuestionAnswer(TypedDict):
    selected: NotRequired[list[str]]
    custom: NotRequired[str]


class QuestionReply(TypedDict):
    """Either ``answers`` covering every question id, or ``canceled: true``."""

    answers: NotRequired[dict[str, QuestionAnswer]]
    canceled: NotRequired[bool]
    feedback: NotRequired[str]


class HostToolDeclaration(TypedDict):
    """A tool the host implements; the model's calls arrive as ``host_tool`` interactions."""

    name: str
    description: str
    schema: dict[str, Any]
    risk: HostToolRisk
    # Seconds the Host waits for ``interaction.respond``; absent means no limit.
    timeout_seconds: NotRequired[float]


class HostToolRequestPayload(TypedDict):
    tool_name: str
    arguments: dict[str, Any]


class HostToolResponse(TypedDict):
    """``text`` reaches the model; ``data`` is an optional JSON payload stored with the result."""

    status: Literal["ok", "error"]
    text: str
    data: NotRequired[Any]
    error: NotRequired[str]


InteractionResponse = ApprovalResponse | PlanReviewResponse | QuestionReply | HostToolResponse


class Capabilities(TypedDict):
    methods: list[str]
    events: list[str]
    interaction_kinds: list[InteractionKind]
    attachment_sources: list[Literal["path", "data_base64"]]
    features: dict[str, bool]


# --- method params and results ---------------------------------------------


class SessionParams(TypedDict):
    session_id: str


class SessionOpenParams(TypedDict):
    session_id: str
    config: SessionConfig
    run_id: NotRequired[str]
    auto_wake: NotRequired[bool]
    protocol_version: NotRequired[int]
    # Tools the host implements; fixed for the session. Names must not clash
    # with first-party or MCP tools (configuration_error).
    host_tools: NotRequired[list[HostToolDeclaration]]


class SessionOpenResult(TypedDict):
    """``session`` describes the loaded run; null when the session opened a fresh run."""

    state: SessionState
    session: SessionInfo | None
    recovery: RecoveryInfo | None


class SessionCloseResult(TypedDict):
    saved: bool
    save_error: str | None
    close_error: str | None


class HistoryResult(TypedDict):
    run_id: str
    messages: list[Message]
    artifacts: list[Artifact]
    usage: Usage


class SessionLoadRunParams(SessionParams):
    run_id: str


class SessionNewRunParams(SessionParams):
    discard_unsaved: NotRequired[bool]


class RunResult(TypedDict):
    session: SessionInfo
    recovery: RecoveryInfo | None


class NotifyParams(SessionParams):
    source: str
    text: str


class EmptyResult(TypedDict):
    pass


class TurnStartParams(SessionParams):
    text: str
    plan: NotRequired[bool]
    context: NotRequired[list[HostContextItem]]
    attachments: NotRequired[list[Attachment]]
    timeout: NotRequired[float]


class TurnResumeParams(SessionParams):
    timeout: NotRequired[float]


class TurnAccepted(TypedDict):
    turn_id: str
    run_id: str
    trigger: TurnTrigger


class StopResult(TypedDict):
    requested: bool


class SteerParams(SessionParams):
    text: str


class SteerResult(TypedDict):
    status: SteerStatus
    steer_id: str


class InteractionRespondParams(SessionParams):
    interaction_id: str
    response: InteractionResponse


class TaskListResult(TypedDict):
    tasks: list[BackgroundTaskInfo]


class TaskKillParams(SessionParams):
    kind: BackgroundTaskKind
    task_id: str


class TaskKillResult(TypedDict):
    status: KillStatus
    message: str


class PlanExitResult(TypedDict):
    exited: bool


class ModelListResult(TypedDict):
    models: list[ModelInfo]


class ModelReasoningParams(SessionParams):
    provider: str
    model: str


class ModelSetParams(SessionParams):
    provider: str
    model: str
    reasoning: NotRequired[str]


class RecoveryGetResult(TypedDict):
    recovery: RecoveryInfo | None


class RecoveryRetryParams(SessionParams):
    force: NotRequired[bool]


class RecoveryResult(TypedDict):
    recovery: RecoveryInfo


# --- events ----------------------------------------------------------------


class HostReadyEvent(TypedDict):
    protocol_version: int
    host_version: str
    capabilities: Capabilities


class TurnEventBase(TypedDict):
    session_id: str
    run_id: str
    turn_id: str
    sequence: int
    ts: float


class TurnStartedEvent(TurnEventBase):
    trigger: TurnTrigger


class TextDeltaEvent(TurnEventBase):
    message_id: str
    text: str
    attempt: int
    # Characters of this message dropped before `text` under output backlog; 0 when nothing was.
    omitted_chars: int


class TextResetEvent(TurnEventBase):
    message_id: str
    attempt: int


class MessageCompletedEvent(TurnEventBase):
    message_id: str
    message: Message


class ToolStartedEvent(TurnEventBase):
    tool_call_id: str
    step_id: str
    name: str
    arguments: dict[str, Any]


class ToolOutputEvent(TurnEventBase):
    tool_call_id: str
    step_id: str
    stream: str
    text: str
    # Characters of this stream dropped before `text`; 0 when nothing was.
    omitted_chars: int


class ToolCompletedEvent(TurnEventBase):
    step_id: str
    tool_call: ToolCall


class TurnRetryingEvent(TurnEventBase):
    message_id: str
    attempt: int
    next_attempt: int
    delay_seconds: float
    phase: str
    error_type: str


class SteerDeliveredEvent(TurnEventBase):
    steer_id: str
    text: str


class TaskStartedEvent(TurnEventBase):
    kind: BackgroundTaskKind
    task_id: str
    description: str
    tool_call_id: str
    step_id: str


class TaskFinishedEvent(TurnEventBase):
    kind: BackgroundTaskKind
    task_id: str
    reason: TaskFinishReason
    ended_by: TaskEndedBy
    exit_code: int | None
    outcome: str
    answer_uri: str


class SteerReturnedEvent(TypedDict):
    session_id: str
    run_id: str
    turn_id: str
    texts: list[str]


class TurnFinishedEvent(TurnEventBase):
    result: TurnResult


class InteractionRequestedEvent(TypedDict):
    session_id: str
    run_id: str
    turn_id: str
    interaction_id: str
    kind: InteractionKind
    tool_call_id: str
    step_id: str
    request: ApprovalRequestPayload | PlanReviewRequestPayload | QuestionRequestPayload | HostToolRequestPayload


class InteractionResolvedEvent(TypedDict):
    session_id: str
    turn_id: str
    interaction_id: str
    outcome: InteractionOutcome
    reason: InteractionEndReason


class SessionErrorEvent(TypedDict):
    session_id: str
    reason: str
    message: str
    turn_id: str | None


class SessionResyncRequiredEvent(TypedDict):
    """Live progress was dropped while output backed up; rebuild views from a snapshot."""

    session_id: str
    dropped_events: int
    dropped_bytes: int
    turn_ids: list[str]


@dataclass(frozen=True)
class MethodSpec:
    params: type
    result: type
    # Accepted while a turn runs; idle-only methods answer busy instead.
    during_turn: bool


METHODS: dict[str, MethodSpec] = {
    "session.open": MethodSpec(SessionOpenParams, SessionOpenResult, False),
    "session.close": MethodSpec(SessionParams, SessionCloseResult, True),
    "session.get_state": MethodSpec(SessionParams, SessionState, True),
    "session.history": MethodSpec(SessionParams, HistoryResult, False),
    "session.load_run": MethodSpec(SessionLoadRunParams, RunResult, False),
    "session.new_run": MethodSpec(SessionNewRunParams, RunResult, False),
    "session.save_run": MethodSpec(SessionParams, RunResult, False),
    "session.notify": MethodSpec(NotifyParams, EmptyResult, True),
    "turn.start": MethodSpec(TurnStartParams, TurnAccepted, False),
    "turn.resume": MethodSpec(TurnResumeParams, TurnAccepted, False),
    "turn.stop": MethodSpec(SessionParams, StopResult, True),
    "turn.steer": MethodSpec(SteerParams, SteerResult, True),
    "interaction.respond": MethodSpec(InteractionRespondParams, EmptyResult, True),
    "task.list": MethodSpec(SessionParams, TaskListResult, True),
    "task.kill": MethodSpec(TaskKillParams, TaskKillResult, True),
    "plan.exit": MethodSpec(SessionParams, PlanExitResult, False),
    "model.list": MethodSpec(SessionParams, ModelListResult, True),
    "model.reasoning_options": MethodSpec(ModelReasoningParams, ReasoningOptions, True),
    "model.set": MethodSpec(ModelSetParams, ModelSwitchResult, False),
    "recovery.get": MethodSpec(SessionParams, RecoveryGetResult, False),
    "recovery.retry": MethodSpec(RecoveryRetryParams, RecoveryResult, False),
    "recovery.abandon": MethodSpec(SessionParams, RecoveryResult, False),
}

EVENTS: dict[str, type] = {
    "host.ready": HostReadyEvent,
    "turn.started": TurnStartedEvent,
    "text.delta": TextDeltaEvent,
    "text.reset": TextResetEvent,
    "message.completed": MessageCompletedEvent,
    "tool.started": ToolStartedEvent,
    "tool.output": ToolOutputEvent,
    "tool.completed": ToolCompletedEvent,
    "turn.retrying": TurnRetryingEvent,
    "steer.delivered": SteerDeliveredEvent,
    "steer.returned": SteerReturnedEvent,
    "task.started": TaskStartedEvent,
    "task.finished": TaskFinishedEvent,
    "turn.finished": TurnFinishedEvent,
    "interaction.requested": InteractionRequestedEvent,
    "interaction.resolved": InteractionResolvedEvent,
    "session.error": SessionErrorEvent,
    "session.resync_required": SessionResyncRequiredEvent,
}

# Literal aliases the TypeScript generator names instead of inlining.
NAMED_ALIASES: dict[str, Any] = {
    "ClientState": ClientState,
    "TurnTrigger": TurnTrigger,
    "TurnStatus": TurnStatus,
    "FinishReason": FinishReason,
    "BackgroundTaskKind": BackgroundTaskKind,
    "ToolMode": ToolMode,
    "ApprovalSetting": ApprovalSetting,
    "OnDenied": OnDenied,
    "RunStoreSetting": RunStoreSetting,
    "RiskName": RiskName,
    "InteractionKind": InteractionKind,
    "HostToolRisk": HostToolRisk,
    "ErrorReason": ErrorReason,
    "OutputMode": OutputMode,
}

INTERACTION_KINDS: tuple[str, ...] = typing.get_args(InteractionKind)
ATTACHMENT_SOURCES: tuple[str, ...] = ("path", "data_base64")


# --- validation ------------------------------------------------------------


def _is_typeddict(tp: Any) -> bool:
    return isinstance(tp, type) and issubclass(tp, dict) and hasattr(tp, "__required_keys__")


def _typed_dict_fields(tp: Any) -> tuple[dict[str, Any], frozenset[str]]:
    """Resolve field types and required keys even when annotations are deferred."""
    hints = typing.get_type_hints(tp, include_extras=True)
    required = set(tp.__required_keys__)
    for key, hint in hints.items():
        origin = typing.get_origin(hint)
        if origin is NotRequired:
            required.discard(key)
        elif origin is typing.Required:
            required.add(key)
        else:
            continue
        hints[key] = typing.get_args(hint)[0]
    return hints, frozenset(required)


def validate(value: Any, tp: Any, path: str = "params") -> list[str]:
    """Return human-readable problems with ``value`` against ``tp`` (empty if valid).

    TypedDicts reject unknown keys: the host is strict about what it accepts.
    """
    if tp is Any:
        return []
    if tp is type(None) or tp is None:
        return [] if value is None else [f"{path}: expected null"]
    if tp is bool:
        return [] if type(value) is bool else [f"{path}: expected boolean"]
    if tp is int:
        return [] if type(value) is int else [f"{path}: expected integer"]
    if tp is float:
        ok = type(value) in (int, float) and value == value and value not in (float("inf"), float("-inf"))
        return [] if ok else [f"{path}: expected finite number"]
    if tp is str:
        return [] if isinstance(value, str) else [f"{path}: expected string"]
    origin = typing.get_origin(tp)
    if origin is Literal:
        allowed = typing.get_args(tp)
        return [] if value in allowed and type(value) is str else [f"{path}: expected one of {list(allowed)}"]
    if origin in (Union, types.UnionType):
        variants = typing.get_args(tp)
        problems: list[str] = []
        for variant in variants:
            found = validate(value, variant, path)
            if not found:
                return []
            problems.extend(found)
        return [f"{path}: matches none of the allowed shapes ({'; '.join(problems)})"]
    if origin is list:
        if not isinstance(value, list):
            return [f"{path}: expected array"]
        (item,) = typing.get_args(tp)
        return [p for i, element in enumerate(value) for p in validate(element, item, f"{path}[{i}]")]
    if origin is dict:
        if not isinstance(value, dict):
            return [f"{path}: expected object"]
        _, item = typing.get_args(tp)
        return [p for key, element in value.items() for p in validate(element, item, f"{path}.{key}")]
    if _is_typeddict(tp):
        if not isinstance(value, dict):
            return [f"{path}: expected object"]
        hints, required = _typed_dict_fields(tp)
        problems = [f"{path}.{key}: unknown field" for key in value if key not in hints]
        problems += [f"{path}.{key}: required" for key in sorted(required) if key not in value]
        for key, element in value.items():
            if key in hints:
                problems += validate(element, hints[key], f"{path}.{key}")
        return problems
    raise TypeError(f"unsupported protocol type: {tp!r}")
