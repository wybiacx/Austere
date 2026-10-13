from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from austere.api.types import BackgroundTaskKind, SDKMessage, SDKToolCall, TurnResult, TurnTrigger


@dataclass(frozen=True, kw_only=True)
class SDKEvent:
    run_id: str
    turn_id: str
    sequence: int
    ts: float


@dataclass(frozen=True, kw_only=True)
class TurnStarted(SDKEvent):
    trigger: TurnTrigger = "message"
    type: Literal["turn_started"] = field(default="turn_started", init=False)


@dataclass(frozen=True, kw_only=True)
class TextDelta(SDKEvent):
    message_id: str
    text: str
    attempt: int
    type: Literal["text_delta"] = field(default="text_delta", init=False)


@dataclass(frozen=True, kw_only=True)
class TextReset(SDKEvent):
    message_id: str
    attempt: int
    type: Literal["text_reset"] = field(default="text_reset", init=False)


@dataclass(frozen=True, kw_only=True)
class MessageCompleted(SDKEvent):
    message_id: str
    message: SDKMessage
    type: Literal["message_completed"] = field(default="message_completed", init=False)


@dataclass(frozen=True, kw_only=True)
class ToolStarted(SDKEvent):
    tool_call_id: str
    step_id: str
    name: str
    arguments: dict[str, Any]
    type: Literal["tool_started"] = field(default="tool_started", init=False)


@dataclass(frozen=True, kw_only=True)
class ToolOutputDelta(SDKEvent):
    tool_call_id: str
    step_id: str
    stream: str
    text: str
    # Characters of this stream dropped before ``text``: the producer bounds
    # each live delta, and a full TurnStream merges deltas keeping the tail.
    omitted_chars: int = 0
    type: Literal["tool_output_delta"] = field(default="tool_output_delta", init=False)


@dataclass(frozen=True, kw_only=True)
class ToolCompleted(SDKEvent):
    step_id: str
    tool_call: SDKToolCall
    type: Literal["tool_completed"] = field(default="tool_completed", init=False)


@dataclass(frozen=True, kw_only=True)
class Retrying(SDKEvent):
    message_id: str
    attempt: int
    next_attempt: int
    delay_seconds: float
    phase: str
    error_type: str
    type: Literal["retrying"] = field(default="retrying", init=False)


@dataclass(frozen=True, kw_only=True)
class UserSteered(SDKEvent):
    """An accepted steer reached history and the running turn continues with it."""

    steer_id: str
    text: str
    type: Literal["user_steered"] = field(default="user_steered", init=False)


@dataclass(frozen=True, kw_only=True)
class BackgroundTaskStarted(SDKEvent):
    """A tool call in this turn started a background task."""

    kind: BackgroundTaskKind
    task_id: str
    description: str
    tool_call_id: str
    step_id: str
    type: Literal["background_task_started"] = field(default="background_task_started", init=False)


@dataclass(frozen=True, kw_only=True)
class BackgroundTaskFinished(SDKEvent):
    """The agent has learned that a background task ended.

    ``reason`` is ``exited`` (shell), ``completed`` (explore; ``outcome`` holds
    its status) or ``killed`` (``ended_by`` names the agent or the host).
    """

    kind: BackgroundTaskKind
    task_id: str
    reason: Literal["exited", "completed", "killed"]
    ended_by: Literal["", "agent", "host"] = ""
    exit_code: int | None = None
    outcome: str = ""
    answer_uri: str = ""
    type: Literal["background_task_finished"] = field(default="background_task_finished", init=False)


@dataclass(frozen=True, kw_only=True)
class TurnFinished(SDKEvent):
    result: TurnResult
    type: Literal["turn_finished"] = field(default="turn_finished", init=False)


TurnEvent = (
    TurnStarted
    | TextDelta
    | TextReset
    | MessageCompleted
    | ToolStarted
    | ToolOutputDelta
    | ToolCompleted
    | Retrying
    | UserSteered
    | BackgroundTaskStarted
    | BackgroundTaskFinished
    | TurnFinished
)
