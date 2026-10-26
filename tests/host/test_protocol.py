"""Host protocol schema, SDK drift guards, event mapping and JSON-RPC dispatch."""

from __future__ import annotations

import asyncio
import json
import typing
from dataclasses import fields

import pytest

import austere
from austere.host import mapping, protocol
from austere.host.dispatch import Dispatcher, Reply, RpcError


def _keys(td: type) -> set[str]:
    return set(typing.get_type_hints(td))


def _dataclass_fields(cls: type) -> set[str]:
    return {f.name for f in fields(cls)}


# --- validator ---------------------------------------------------------------


def test_validate_accepts_required_and_optional_fields():
    params = {"session_id": "s1", "config": {"home": "/tmp/h"}}
    assert protocol.validate(params, protocol.SessionOpenParams) == []
    assert protocol.validate({**params, "run_id": "r1", "auto_wake": False}, protocol.SessionOpenParams) == []


def test_validate_resolves_deferred_required_and_optional_fields():
    # Future annotations reproduce Cython's deferred TypedDict field metadata.
    class Base(typing.TypedDict):
        session_id: str
        note: typing.NotRequired[str]

    class Params(Base, total=False):
        text: typing.Required[str]
        timeout: float

    assert protocol.validate({"session_id": "s", "text": "hello"}, Params) == []
    assert protocol.validate({}, Params) == ["params.session_id: required", "params.text: required"]
    assert protocol.validate({"session_id": "s", "text": "hello", "note": 3}, Params) == [
        "params.note: expected string"
    ]
    assert protocol.validate({"session_id": "s", "text": "hello", "timeout": "soon"}, Params) == [
        "params.timeout: expected finite number"
    ]


def test_validate_rejects_unknown_missing_and_mistyped_fields():
    problems = protocol.validate({"session_id": 1, "extra": True}, protocol.SessionOpenParams)
    assert "params.extra: unknown field" in problems
    assert "params.config: required" in problems
    assert "params.session_id: expected string" in problems


def test_validate_distinguishes_bool_int_and_number():
    assert protocol.validate(True, int) == ["params: expected integer"]
    assert protocol.validate(1, bool) == ["params: expected boolean"]
    assert protocol.validate(2, float) == []
    assert protocol.validate(float("nan"), float) == ["params: expected finite number"]


def test_validate_checks_literals_lists_and_unions():
    assert protocol.validate({"session_id": "s", "kind": "gpu", "task_id": "t"}, protocol.TaskKillParams) == [
        "params.kind: expected one of ['shell', 'explore']"
    ]
    attachments = [{"path": "a.txt"}, {"data_base64": "AA==", "mime_type": "image/png"}]
    params = {"session_id": "s", "text": "hi", "attachments": attachments}
    assert protocol.validate(params, protocol.TurnStartParams) == []
    bad = protocol.validate({**params, "attachments": [{"url": "x"}]}, protocol.TurnStartParams)
    assert len(bad) == 1 and "matches none of the allowed shapes" in bad[0]


# --- drift against the SDK -----------------------------------------------------


def test_session_config_mirrors_client_config_except_read_settings():
    assert _keys(protocol.SessionConfig) == _dataclass_fields(austere.ClientConfig) - {"read_settings"}
    assert protocol.SessionConfig.__required_keys__ == frozenset({"home"})


@pytest.mark.parametrize(
    ("schema", "sdk_type", "dropped", "added"),
    [
        (protocol.Message, austere.SDKMessage, set(), set()),
        (protocol.Artifact, austere.SDKArtifact, set(), set()),
        (protocol.Usage, austere.SDKUsage, set(), set()),
        (protocol.ToolCall, austere.SDKToolCall, set(), set()),
        (protocol.Termination, austere.SDKTermination, set(), set()),
        (protocol.FilesystemEffect, austere.SDKFilesystemEffect, set(), set()),
        (protocol.TurnError, austere.SDKError, set(), set()),
        (protocol.TurnResult, austere.TurnResult, {"returned_steers"}, set()),
        (protocol.HostContextItem, austere.HostContext, set(), set()),
        (protocol.SessionInfo, austere.SessionInfo, set(), set()),
        (protocol.RecoveryWarning, austere.RecoveryWarning, set(), set()),
        (protocol.RecoveryInfo, austere.RollbackRecoveryInfo, set(), {"pending"}),
        (protocol.HistoryResult, austere.HistorySnapshot, set(), set()),
        (protocol.BackgroundTaskInfo, austere.BackgroundTask, set(), set()),
        (protocol.TaskKillResult, austere.BackgroundKillResult, set(), set()),
        (protocol.ModelInfo, austere.ModelInfo, set(), set()),
        (protocol.ReasoningOptions, austere.ReasoningOptions, set(), set()),
        (protocol.ModelSwitchResult, austere.ModelSwitchResult, set(), set()),
        (protocol.SteerResult, austere.SteerResult, set(), set()),
        (protocol.ApprovalPreview, austere.ApprovalPreview, set(), set()),
        (protocol.Question, austere.Question, set(), set()),
        (protocol.QuestionChoice, austere.QuestionChoice, set(), set()),
        (
            protocol.SessionState,
            austere.ClientStatus,
            set(),
            {
                "session_id",
                "interaction_id",
                "auto_wake",
                "auto_wake_suspended",
                "output_backlog_bytes",
                "output_mode",
            },
        ),
    ],
)
def test_protocol_shapes_track_sdk_dataclasses(schema, sdk_type, dropped, added):
    assert _keys(schema) == (_dataclass_fields(sdk_type) - dropped) | added


@pytest.mark.parametrize(
    ("method", "sdk_event", "added"),
    [
        ("turn.started", austere.TurnStarted, set()),
        # The host trims backlogged text deltas itself; the SDK never does.
        ("text.delta", austere.TextDelta, {"omitted_chars"}),
        ("text.reset", austere.TextReset, set()),
        ("message.completed", austere.MessageCompleted, set()),
        ("tool.started", austere.ToolStarted, set()),
        ("tool.output", austere.ToolOutputDelta, set()),
        ("tool.completed", austere.ToolCompleted, set()),
        ("turn.retrying", austere.Retrying, set()),
        ("steer.delivered", austere.UserSteered, set()),
        ("task.started", austere.BackgroundTaskStarted, set()),
        ("task.finished", austere.BackgroundTaskFinished, set()),
        ("turn.finished", austere.TurnFinished, set()),
    ],
)
def test_turn_events_carry_every_sdk_field_plus_session_id(method, sdk_event, added):
    assert _keys(protocol.EVENTS[method]) == (_dataclass_fields(sdk_event) - {"type"}) | {"session_id"} | added


def test_every_sdk_event_type_is_mapped():
    mapped = {
        austere.TurnStarted,
        austere.TextDelta,
        austere.TextReset,
        austere.MessageCompleted,
        austere.ToolStarted,
        austere.ToolOutputDelta,
        austere.ToolCompleted,
        austere.Retrying,
        austere.UserSteered,
        austere.BackgroundTaskStarted,
        austere.BackgroundTaskFinished,
        austere.TurnFinished,
    }
    assert set(typing.get_args(austere.TurnEvent)) == mapped


def test_literal_aliases_follow_the_sdk():
    assert typing.get_args(protocol.ToolMode) == ("host", "sandbox")
    assert set(typing.get_args(protocol.RiskName)) == {level.value for level in austere.RiskLevel}
    assert set(typing.get_args(protocol.ErrorReason)) == set(protocol.ERROR_CODES)


def test_error_codes_are_unique_and_application_codes_use_the_server_range():
    codes = list(protocol.ERROR_CODES.values())
    assert len(codes) == len(set(codes))
    standard = {"parse_error", "invalid_request", "method_not_found", "invalid_params", "internal_error"}
    for reason, code in protocol.ERROR_CODES.items():
        if reason not in standard:
            assert -32099 <= code <= -32000, reason


# --- mapping -------------------------------------------------------------------


def _base(sequence: int = 1) -> dict:
    return {"run_id": "run-1", "turn_id": "turn-1", "sequence": sequence, "ts": 1.5}


def _result(**overrides) -> austere.TurnResult:
    values = {
        "answer": "done",
        "run_id": "run-1",
        "status": "completed",
        "messages": [austere.SDKMessage("assistant", "done", id="m1")],
        "tool_calls": [
            austere.SDKToolCall(
                "c1", "bash", {"command": "ls"}, termination=austere.SDKTermination("canceled", "stop", "user")
            )
        ],
        "artifacts": [],
        "usage": austere.SDKUsage(total_tokens=3),
        "turn_id": "turn-1",
        "finish_reason": "final_answer",
    }
    return austere.TurnResult(**{**values, **overrides})


SAMPLE_EVENTS = [
    austere.TurnStarted(**_base(), trigger="wake"),
    austere.TextDelta(**_base(), message_id="m1", text="hi", attempt=1),
    austere.TextReset(**_base(), message_id="m1", attempt=2),
    austere.MessageCompleted(
        **_base(), message_id="m1", message=austere.SDKMessage("user", "q", context=(austere.HostContext("l", "c"),))
    ),
    austere.ToolStarted(**_base(), tool_call_id="c1", step_id="s1", name="bash", arguments={"a": [1, 2]}),
    austere.ToolOutputDelta(**_base(), tool_call_id="c1", step_id="s1", stream="stdout", text="x", omitted_chars=7),
    austere.ToolCompleted(**_base(), step_id="s1", tool_call=austere.SDKToolCall("c1", "bash", {})),
    austere.Retrying(
        **_base(), message_id="m1", attempt=1, next_attempt=2, delay_seconds=0.5, phase="p", error_type="E"
    ),
    austere.UserSteered(**_base(), steer_id="st1", text="also"),
    austere.BackgroundTaskStarted(
        **_base(), kind="shell", task_id="b1", description="sleep", tool_call_id="c1", step_id="s1"
    ),
    austere.BackgroundTaskFinished(**_base(), kind="explore", task_id="x1", reason="killed", ended_by="host"),
    austere.TurnFinished(**_base(), result=_result()),
]


@pytest.mark.parametrize("event", SAMPLE_EVENTS, ids=lambda event: event.type)
def test_mapped_events_satisfy_their_schema(event):
    for method, params in mapping.turn_event("sess-1", event):
        assert protocol.validate(params, protocol.EVENTS[method]) == []
        json.dumps(params)


def test_output_deltas_always_report_omitted_chars():
    [(_, text)] = mapping.turn_event("sess-1", austere.TextDelta(**_base(), message_id="m1", text="hi", attempt=1))
    [(_, tool)] = mapping.turn_event(
        "sess-1", austere.ToolOutputDelta(**_base(), tool_call_id="c1", step_id="s1", stream="stdout", text="x")
    )
    [(_, gapped)] = mapping.turn_event(
        "sess-1",
        austere.ToolOutputDelta(**_base(), tool_call_id="c1", step_id="s1", stream="stdout", text="x", omitted_chars=7),
    )
    assert (text["omitted_chars"], tool["omitted_chars"], gapped["omitted_chars"]) == (0, 0, 7)


def test_turn_finished_emits_returned_steers_first_and_drops_them_from_the_result():
    event = austere.TurnFinished(**_base(), result=_result(returned_steers=("a", "b")))
    messages = mapping.turn_event("sess-1", event)

    assert [method for method, _ in messages] == ["steer.returned", "turn.finished"]
    assert messages[0][1] == {"session_id": "sess-1", "run_id": "run-1", "turn_id": "turn-1", "texts": ["a", "b"]}
    assert "returned_steers" not in messages[1][1]["result"]


def test_turn_finished_without_returned_steers_emits_only_turn_finished():
    messages = mapping.turn_event("sess-1", austere.TurnFinished(**_base(), result=_result()))
    assert [method for method, _ in messages] == ["turn.finished"]


def test_session_state_relabels_plan_review_and_reports_host_fields():
    status = austere.ClientStatus(
        "awaiting_interaction", run_id="r", turn_id="t", turn_trigger="plan", interaction="approval"
    )
    output = {"output_backlog_bytes": 4096, "output_mode": "trimming"}
    state = mapping.session_state(
        "sess-1",
        status,
        interaction_kind="plan_review",
        interaction_id="i1",
        auto_wake=True,
        auto_wake_suspended=False,
        **output,
    )
    assert protocol.validate(state, protocol.SessionState) == []
    assert (state["interaction"], state["interaction_id"]) == ("plan_review", "i1")
    assert (state["output_backlog_bytes"], state["output_mode"]) == (4096, "trimming")

    idle = mapping.session_state(
        "sess-1",
        austere.ClientStatus("idle"),
        interaction_kind=None,
        interaction_id="stale",
        auto_wake=False,
        auto_wake_suspended=False,
        **output,
    )
    assert (idle["interaction"], idle["interaction_id"]) == (None, None)


def test_recovery_info_reports_pending():
    info = austere.RollbackRecoveryInfo("op", "cp", "restoring", restored_paths=("a",))
    data = mapping.recovery_info(info)
    assert protocol.validate(data, protocol.RecoveryInfo) == []
    assert data["pending"] is True and data["restored_paths"] == ["a"]
    assert mapping.recovery_info(None) is None


def test_interaction_payloads_satisfy_their_schema():
    preview = austere.ApprovalPreview("exit_plan_mode", "/plans/p.md", "plan", content="# Plan")
    approval = austere.ApprovalRequest("r", "c1", "s1", "exit_plan_mode", {}, "safe", None, preview)
    question = austere.QuestionRequest(
        "r", "c2", "s2", (austere.Question("q1", "Pick", (austere.QuestionChoice("a", "A"),)),)
    )

    assert protocol.validate(mapping.approval_payload(approval), protocol.ApprovalRequestPayload) == []
    assert mapping.plan_review_payload(approval) == {"plan": "# Plan", "path": "/plans/p.md"}
    assert protocol.validate(mapping.question_payload(question), protocol.QuestionRequestPayload) == []
    call = austere.HostToolCall("echo", {"text": "hi"}, run_id="r", step_id="s3", tool_call_id="c3")
    assert protocol.validate(mapping.host_tool_payload(call), protocol.HostToolRequestPayload) == []


# --- dispatcher ----------------------------------------------------------------


class _Outbox:
    def __init__(self):
        self.messages: list[dict] = []

    def send(self, message: dict) -> None:
        self.messages.append(message)


def _request(method: str, params: dict | None = None, request_id=1) -> str:
    message = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        message["params"] = params
    return json.dumps(message)


async def _dispatch(*lines: str, handlers: dict | None = None) -> list[dict]:
    outbox = _Outbox()
    dispatcher = Dispatcher(outbox)
    for method, handler in (handlers or {}).items():
        dispatcher.register(method, handler)
    for line in lines:
        dispatcher.submit(line)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    return outbox.messages


def _reason(message: dict) -> str:
    assert message["error"]["code"] == protocol.ERROR_CODES[message["error"]["data"]["reason"]]
    return message["error"]["data"]["reason"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("line", "reason", "request_id"),
    [
        ("{not json", "parse_error", None),
        ("[]", "invalid_request", None),
        ('"text"', "invalid_request", None),
        ('{"jsonrpc": "2.0", "method": "session.get_state"}', "invalid_request", None),
        ('{"jsonrpc": "2.0", "id": true, "method": "session.get_state"}', "invalid_request", None),
        ('{"jsonrpc": "1.0", "id": 4, "method": "session.get_state"}', "invalid_request", 4),
        ('{"jsonrpc": "2.0", "id": 5, "method": "session.get_state", "extra": 1}', "invalid_request", 5),
        ('{"jsonrpc": "2.0", "id": "a", "method": 3}', "invalid_request", "a"),
        ('{"jsonrpc": "2.0", "id": 6, "method": "nope"}', "method_not_found", 6),
        ('{"jsonrpc": "2.0", "id": 7, "method": "session.get_state", "params": []}', "invalid_params", 7),
    ],
)
async def test_malformed_requests_are_answered_with_errors(line, reason, request_id):
    async def handler(params):
        return {}

    (message,) = await _dispatch(line, handlers={"session.get_state": handler})
    assert message["id"] == request_id
    assert _reason(message) == reason


@pytest.mark.asyncio
async def test_invalid_params_list_every_problem_and_skip_the_handler():
    called = []

    async def handler(params):
        called.append(params)
        return {}

    (message,) = await _dispatch(
        _request("turn.steer", {"session_id": "s", "text": 3, "x": 1}), handlers={"turn.steer": handler}
    )
    assert _reason(message) == "invalid_params"
    assert set(message["error"]["data"]["errors"]) == {"params.x: unknown field", "params.text: expected string"}
    assert called == []


@pytest.mark.asyncio
async def test_results_and_handler_errors_are_correlated_by_id():
    async def ok(params):
        return {"requested": True}

    async def busy(params):
        raise RpcError("busy", "a turn is running")

    async def state(params):
        raise austere.AustereStateError("not now")

    async def failing(params):
        raise austere.AustereExecutionError("boom", code="background_kill_failed")

    async def crash(params):
        raise RuntimeError("bug")

    messages = await _dispatch(
        _request("turn.stop", {"session_id": "s"}, "a"),
        _request("turn.start", {"session_id": "s", "text": "hi"}, "b"),
        _request("plan.exit", {"session_id": "s"}, "c"),
        _request("task.kill", {"session_id": "s", "kind": "shell", "task_id": "t"}, "d"),
        _request("task.list", {"session_id": "s"}, "e"),
        handlers={"turn.stop": ok, "turn.start": busy, "plan.exit": state, "task.kill": failing, "task.list": crash},
    )
    by_id = {message["id"]: message for message in messages}

    assert by_id["a"] == {"jsonrpc": "2.0", "id": "a", "result": {"requested": True}}
    assert _reason(by_id["b"]) == "busy"
    assert _reason(by_id["c"]) == "state_error"
    assert _reason(by_id["d"]) == "execution_error"
    assert by_id["d"]["error"]["data"]["code"] == "background_kill_failed"
    assert _reason(by_id["e"]) == "internal_error"


@pytest.mark.asyncio
async def test_reply_callback_runs_after_the_response_is_queued():
    outbox = _Outbox()
    seen: list[int] = []

    async def start(params):
        return Reply({"turn_id": "t", "run_id": "r", "trigger": "message"}, lambda: seen.append(len(outbox.messages)))

    dispatcher = Dispatcher(outbox)
    dispatcher.register("turn.start", start)
    dispatcher.submit(_request("turn.start", {"session_id": "s", "text": "hi"}))
    await dispatcher.settle(1)

    assert outbox.messages[0]["result"]["turn_id"] == "t"
    assert seen == [1]


def test_register_rejects_methods_outside_the_protocol():
    with pytest.raises(ValueError):
        Dispatcher(_Outbox()).register("session.teleport", None)  # type: ignore[arg-type]
