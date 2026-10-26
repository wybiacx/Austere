"""Project public SDK objects onto protocol dictionaries (pure functions)."""

from __future__ import annotations

from dataclasses import asdict, fields, is_dataclass
from typing import Any

from austere.api import (
    ApprovalRequest,
    BackgroundKillResult,
    BackgroundTask,
    BackgroundTaskFinished,
    BackgroundTaskStarted,
    ClientStatus,
    HistorySnapshot,
    HostToolCall,
    MessageCompleted,
    ModelInfo,
    ModelSwitchResult,
    QuestionRequest,
    ReasoningOptions,
    Retrying,
    RollbackRecoveryInfo,
    SessionInfo,
    TextDelta,
    TextReset,
    ToolCompleted,
    ToolOutputDelta,
    ToolStarted,
    TurnEvent,
    TurnFinished,
    TurnResult,
    TurnStarted,
    UserSteered,
)


def jsonable(value: Any) -> Any:
    """Dataclasses become dicts and tuples become lists, recursively."""
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: jsonable(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, dict):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    return value


def turn_result(result: TurnResult) -> dict[str, Any]:
    data = jsonable(result)
    data.pop("returned_steers", None)
    return data


def session_info(info: SessionInfo) -> dict[str, Any]:
    return jsonable(info)


def recovery_info(info: RollbackRecoveryInfo | None) -> dict[str, Any] | None:
    if info is None:
        return None
    return {**jsonable(info), "pending": info.pending}


def history(snapshot: HistorySnapshot) -> dict[str, Any]:
    return jsonable(snapshot)


def background_task(task: BackgroundTask) -> dict[str, Any]:
    return jsonable(task)


def kill_result(result: BackgroundKillResult) -> dict[str, Any]:
    return jsonable(result)


def model_info(info: ModelInfo) -> dict[str, Any]:
    return jsonable(info)


def reasoning_options(options: ReasoningOptions) -> dict[str, Any]:
    return jsonable(options)


def model_switch(result: ModelSwitchResult) -> dict[str, Any]:
    return jsonable(result)


def session_state(
    session_id: str,
    status: ClientStatus,
    *,
    interaction_kind: str | None,
    interaction_id: str | None,
    interaction_tool_call_id: str = "",
    auto_wake: bool,
    auto_wake_suspended: bool,
    output_backlog_bytes: int,
    output_mode: str,
) -> dict[str, Any]:
    data = asdict(status)
    if interaction_kind == "host_tool":
        # A host tool call is a tool executing as far as the SDK knows; the
        # frontend still owes its result, so it is reported as the pending interaction.
        data["interaction"] = interaction_kind
        data["interaction_tool_call_id"] = interaction_tool_call_id
    elif data["interaction"] is not None and interaction_kind is not None:
        # The SDK only knows approval/question; plan review is an approval of exit_plan_mode.
        data["interaction"] = interaction_kind
    return {
        "session_id": session_id,
        **data,
        "interaction_id": interaction_id if data["interaction"] is not None else None,
        "auto_wake": auto_wake,
        "auto_wake_suspended": auto_wake_suspended,
        "output_backlog_bytes": output_backlog_bytes,
        "output_mode": output_mode,
    }


def _base(session_id: str, event: TurnEvent) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "run_id": event.run_id,
        "turn_id": event.turn_id,
        "sequence": event.sequence,
        "ts": event.ts,
    }


def turn_event(session_id: str, event: TurnEvent) -> list[tuple[str, dict[str, Any]]]:
    """Protocol events for one SDK stream event, in delivery order."""
    base = _base(session_id, event)
    if isinstance(event, TurnStarted):
        return [("turn.started", {**base, "trigger": event.trigger})]
    if isinstance(event, TextDelta):
        payload = {"message_id": event.message_id, "text": event.text, "attempt": event.attempt}
        return [("text.delta", {**base, **payload, "omitted_chars": 0})]
    if isinstance(event, TextReset):
        return [("text.reset", {**base, "message_id": event.message_id, "attempt": event.attempt})]
    if isinstance(event, MessageCompleted):
        return [("message.completed", {**base, "message_id": event.message_id, "message": jsonable(event.message)})]
    if isinstance(event, ToolStarted):
        payload = {"tool_call_id": event.tool_call_id, "step_id": event.step_id, "name": event.name}
        return [("tool.started", {**base, **payload, "arguments": jsonable(event.arguments)})]
    if isinstance(event, ToolOutputDelta):
        payload = {"tool_call_id": event.tool_call_id, "step_id": event.step_id, "stream": event.stream}
        return [("tool.output", {**base, **payload, "text": event.text, "omitted_chars": event.omitted_chars})]
    if isinstance(event, ToolCompleted):
        return [("tool.completed", {**base, "step_id": event.step_id, "tool_call": jsonable(event.tool_call)})]
    if isinstance(event, Retrying):
        payload = {
            "message_id": event.message_id,
            "attempt": event.attempt,
            "next_attempt": event.next_attempt,
            "delay_seconds": event.delay_seconds,
            "phase": event.phase,
            "error_type": event.error_type,
        }
        return [("turn.retrying", {**base, **payload})]
    if isinstance(event, UserSteered):
        return [("steer.delivered", {**base, "steer_id": event.steer_id, "text": event.text})]
    if isinstance(event, BackgroundTaskStarted):
        payload = {
            "kind": event.kind,
            "task_id": event.task_id,
            "description": event.description,
            "tool_call_id": event.tool_call_id,
            "step_id": event.step_id,
        }
        return [("task.started", {**base, **payload})]
    if isinstance(event, BackgroundTaskFinished):
        payload = {
            "kind": event.kind,
            "task_id": event.task_id,
            "reason": event.reason,
            "ended_by": event.ended_by,
            "exit_code": event.exit_code,
            "outcome": event.outcome,
            "answer_uri": event.answer_uri,
        }
        return [("task.finished", {**base, **payload})]
    if isinstance(event, TurnFinished):
        messages: list[tuple[str, dict[str, Any]]] = []
        if event.result.returned_steers:
            returned = {"session_id": session_id, "run_id": event.run_id, "turn_id": event.turn_id}
            messages.append(("steer.returned", {**returned, "texts": list(event.result.returned_steers)}))
        messages.append(("turn.finished", {**base, "result": turn_result(event.result)}))
        return messages
    raise TypeError(f"unmapped SDK event: {type(event).__name__}")


def approval_payload(request: ApprovalRequest) -> dict[str, Any]:
    return {
        "tool_name": request.tool_name,
        "arguments": jsonable(request.arguments),
        "risk": request.risk,
        "execution_sandboxed": request.execution_sandboxed,
        "preview": jsonable(request.preview),
    }


def plan_review_payload(request: ApprovalRequest) -> dict[str, Any]:
    preview = request.preview
    return {"plan": preview.content if preview else "", "path": preview.path if preview else ""}


def question_payload(request: QuestionRequest) -> dict[str, Any]:
    return {"questions": jsonable(request.questions)}


def host_tool_payload(call: HostToolCall) -> dict[str, Any]:
    return {"tool_name": call.tool_name, "arguments": jsonable(call.arguments)}
