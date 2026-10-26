"""Real-subprocess contract: host-declared tools run as ``host_tool`` interactions."""

from __future__ import annotations

from austere.host import protocol
from tests.helpers.host_process import HostProcess

SCHEMA = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}
ECHO = {"name": "echo", "description": "Echo text back.", "schema": SCHEMA, "risk": "safe"}
ECHO_TURN = {"tools": [{"name": "echo", "args": {"text": "hi"}, "id": "call-echo"}]}


def _reason(error: dict) -> str:
    return error["data"]["reason"]


def _respond(host: HostProcess, interaction_id: str, response: dict) -> dict:
    return host.response(host.request("interaction.respond", {"interaction_id": interaction_id, "response": response}))


def test_capabilities_announce_host_tools(tmp_path):
    with HostProcess(tmp_path) as host:
        capabilities = host.ready["capabilities"]
        assert "host_tool" in capabilities["interaction_kinds"]
        assert capabilities["features"]["host_tools"] is True


def test_round_trip_validation_and_duplicate_answers(tmp_path):
    with HostProcess(tmp_path, [ECHO_TURN, {"text": "done"}]) as host:
        host.open(host_tools=[ECHO])
        accepted = host.call("turn.start", {"text": "say hi"})
        requested = host.next_event("interaction.requested")
        assert protocol.validate(requested, protocol.InteractionRequestedEvent) == []
        assert (requested["kind"], requested["turn_id"]) == ("host_tool", accepted["turn_id"])
        assert requested["request"] == {"tool_name": "echo", "arguments": {"text": "hi"}}
        assert requested["tool_call_id"] == "call-echo"

        state = host.call("session.get_state")
        assert (state["interaction"], state["interaction_id"]) == ("host_tool", requested["interaction_id"])
        assert state["interaction_tool_call_id"] == "call-echo"

        wrong_shape = _respond(host, requested["interaction_id"], {"action": "approve"})
        assert _reason(wrong_shape["error"]) == "invalid_params"
        assert host.call("session.get_state")["interaction"] == "host_tool"

        reply = {"status": "ok", "text": "echo: hi", "data": {"chars": 2}}
        assert _respond(host, requested["interaction_id"], reply)["result"] == {}
        resolved = host.next_event("interaction.resolved")
        assert (resolved["interaction_id"], resolved["outcome"], resolved["reason"]) == (
            requested["interaction_id"],
            "answered",
            "answered",
        )
        duplicate = _respond(host, requested["interaction_id"], reply)["error"]
        assert (_reason(duplicate), duplicate["data"]["outcome"]) == ("interaction_resolved", "answered")

        result = host.next_event("turn.finished")["result"]
        assert result["answer"] == "done"
        call = result["tool_calls"][0]
        assert (call["name"], call["status"], call["result_text"]) == ("echo", "ok", "echo: hi")
        started = [event for event in host.events("tool.started") if event["tool_call_id"] == "call-echo"]
        assert started and started[0]["step_id"] == requested["step_id"]
        assert host.call("session.get_state")["interaction"] is None


def test_error_reply_reaches_the_model_as_a_failed_call(tmp_path):
    with HostProcess(tmp_path, [ECHO_TURN, {"text": "done"}]) as host:
        host.open(config={"on_denied": "continue", "max_steps": 15}, host_tools=[ECHO])
        host.call("turn.start", {"text": "say hi"})
        requested = host.next_event("interaction.requested")
        _respond(host, requested["interaction_id"], {"status": "error", "text": "backend down", "error": "E_DOWN"})
        call = host.next_event("turn.finished")["result"]["tool_calls"][0]
        assert (call["status"], call["result_text"], call["error"]) == ("error", "backend down", "E_DOWN")


def test_stopping_the_turn_cancels_the_pending_call(tmp_path):
    with HostProcess(tmp_path, [ECHO_TURN, {"text": "done"}]) as host:
        host.open(host_tools=[ECHO])
        host.call("turn.start", {"text": "say hi"})
        requested = host.next_event("interaction.requested")
        assert host.call("turn.stop")["requested"] is True
        resolved = host.next_event("interaction.resolved")
        assert (resolved["interaction_id"], resolved["outcome"], resolved["reason"]) == (
            requested["interaction_id"],
            "canceled",
            "turn_ended",
        )
        result = host.next_event("turn.finished")["result"]
        assert result["status"] == "stopped"
        late = _respond(host, requested["interaction_id"], {"status": "ok", "text": "late"})["error"]
        assert (_reason(late), late["data"]["outcome"]) == ("interaction_resolved", "canceled")


def test_timeout_leaves_the_outcome_unknown(tmp_path):
    slow = {**ECHO, "timeout_seconds": 0.5}
    with HostProcess(tmp_path, [ECHO_TURN, {"text": "done"}]) as host:
        host.open(host_tools=[slow])
        host.call("turn.start", {"text": "say hi"})
        requested = host.next_event("interaction.requested")
        resolved = host.next_event("interaction.resolved")
        assert (resolved["interaction_id"], resolved["outcome"], resolved["reason"]) == (
            requested["interaction_id"],
            "canceled",
            "timeout",
        )
        result = host.next_event("turn.finished")["result"]
        call = result["tool_calls"][0]
        assert call["status"] == "timeout"
        assert "outcome is unknown" in call["result_text"]
        assert result["answer"] == "done"
        late = _respond(host, requested["interaction_id"], {"status": "ok", "text": "late"})["error"]
        assert (_reason(late), late["data"]["outcome"]) == ("interaction_resolved", "canceled")


def test_declared_risk_is_approved_before_the_call(tmp_path):
    writer = {**ECHO, "risk": "writes_fs"}
    with HostProcess(tmp_path, [ECHO_TURN, {"text": "done"}]) as host:
        host.open(host_tools=[writer])
        host.call("turn.start", {"text": "say hi"})
        approval = host.next_event("interaction.requested")
        assert approval["kind"] == "approval"
        assert (approval["request"]["tool_name"], approval["request"]["risk"]) == ("echo", "writes_fs")
        _respond(host, approval["interaction_id"], {"action": "approve"})
        host.next_event("interaction.resolved")
        call = host.next_event("interaction.requested")
        assert (call["kind"], call["tool_call_id"]) == ("host_tool", approval["tool_call_id"])
        _respond(host, call["interaction_id"], {"status": "ok", "text": "written"})
        assert host.next_event("turn.finished")["result"]["tool_calls"][0]["status"] == "ok"


def test_denied_approval_never_asks_the_host(tmp_path):
    writer = {**ECHO, "risk": "writes_fs"}
    with HostProcess(tmp_path, [ECHO_TURN, {"text": "done"}]) as host:
        host.open(host_tools=[writer])
        host.call("turn.start", {"text": "say hi"})
        approval = host.next_event("interaction.requested")
        _respond(host, approval["interaction_id"], {"action": "deny"})
        result = host.next_event("turn.finished")["result"]
        assert result["finish_reason"] == "approval_denied"
        assert [event["kind"] for event in host.events("interaction.requested")] == ["approval"]


def test_declarations_are_validated_and_the_session_can_retry(tmp_path):
    with HostProcess(tmp_path, [{"text": "done"}]) as host:
        shape = host.call_error("session.open", {"config": host.config(), "host_tools": [{"name": "x"}]})
        assert _reason(shape) == "invalid_params"

        bad = [
            {**ECHO, "name": "bad name"},
            {**ECHO, "name": "dup"},
            {**ECHO, "name": "dup"},
            {**ECHO, "name": "arr", "schema": {"type": "array"}},
            {**ECHO, "name": "slow", "timeout_seconds": 0},
        ]
        semantic = host.call_error("session.open", {"config": host.config(), "host_tools": bad})
        assert _reason(semantic) == "invalid_params"
        errors = semantic["data"]["errors"]
        assert len(errors) == 4
        assert any("host_tools[0]" in e and "must match" in e for e in errors)
        assert any("host_tools[2]" in e and "duplicate" in e for e in errors)
        assert any("host_tools[3]" in e and "object" in e for e in errors)
        assert any("host_tools[4]" in e and "timeout_seconds" in e for e in errors)

        user_input_tools = [{**ECHO, "risk": "user_input"}]
        user_input = host.call_error("session.open", {"config": host.config(), "host_tools": user_input_tools})
        assert _reason(user_input) == "invalid_params"

        clash_tools = [{**ECHO, "name": "read_file"}]
        clash = host.call_error("session.open", {"config": host.config(), "host_tools": clash_tools})
        assert _reason(clash) == "configuration_error"
        assert "read_file" in clash["message"]

        host.open(host_tools=[ECHO])
        assert host.call("turn.start", {"text": "hello"})["turn_id"]
        assert host.next_event("turn.finished")["result"]["answer"] == "done"
