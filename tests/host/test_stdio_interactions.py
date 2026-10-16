"""Real-subprocess contract: approval, question and plan_review interactions."""

from __future__ import annotations

import pytest

from austere.host import protocol
from tests.helpers.execution_commands import EXECUTION_TOOL_NAME, python_arguments
from tests.helpers.host_process import HostProcess


@pytest.fixture
def execution_turn(tmp_path):
    args = python_arguments(tmp_path / "approval output.py", "print('approved-run')")
    return {"tools": [{"name": EXECUTION_TOOL_NAME, "args": args}]}


QUESTION = {
    "tools": [
        {
            "name": "ask_user_question",
            "args": {"questions": [{"text": "Which market?", "choices": ["Stocks", "Futures"]}]},
        }
    ]
}
PLAN_V1 = "# Plan\n\n1. Fetch data\n"
PLAN_V2 = "# Plan\n\n1. Fetch data\n2. Add retries\n"


def _reason(error: dict) -> str:
    return error["data"]["reason"]


def _respond(host: HostProcess, interaction_id: str, response: dict) -> dict:
    return host.response(host.request("interaction.respond", {"interaction_id": interaction_id, "response": response}))


def test_approval_round_trip_and_duplicate_answers(tmp_path, execution_turn):
    with HostProcess(tmp_path, [execution_turn, {"text": "ran"}]) as host:
        host.open()
        accepted = host.call("turn.start", {"text": "run it"})
        requested = host.next_event("interaction.requested")
        assert protocol.validate(requested, protocol.InteractionRequestedEvent) == []
        assert (requested["kind"], requested["turn_id"]) == ("approval", accepted["turn_id"])
        assert requested["request"]["tool_name"] == EXECUTION_TOOL_NAME
        assert requested["request"]["arguments"]["command"] == execution_turn["tools"][0]["args"]["command"]

        state = host.call("session.get_state")
        assert (state["state"], state["interaction"], state["interaction_id"]) == (
            "awaiting_interaction",
            "approval",
            requested["interaction_id"],
        )
        assert state["interaction_tool_call_id"] == requested["tool_call_id"]

        wrong_shape = _respond(host, requested["interaction_id"], {"action": "revise", "feedback": "x"})
        assert _reason(wrong_shape["error"]) == "invalid_params"
        assert _reason(_respond(host, "no-such-id", {"action": "approve"})["error"]) == "interaction_not_found"

        assert _respond(host, requested["interaction_id"], {"action": "approve"})["result"] == {}
        resolved = host.next_event("interaction.resolved")
        assert (resolved["interaction_id"], resolved["outcome"], resolved["reason"]) == (
            requested["interaction_id"],
            "answered",
            "answered",
        )
        duplicate = _respond(host, requested["interaction_id"], {"action": "deny"})["error"]
        assert (_reason(duplicate), duplicate["data"]["outcome"]) == ("interaction_resolved", "answered")

        result = host.next_event("turn.finished")["result"]
        assert result["answer"] == "ran"
        assert "approved-run" in result["tool_calls"][0]["result_text"]
        assert host.call("session.get_state")["interaction"] is None


def test_denied_approval_stops_the_turn(tmp_path, execution_turn):
    with HostProcess(tmp_path, [execution_turn]) as host:
        host.open()
        host.call("turn.start", {"text": "run it"})
        requested = host.next_event("interaction.requested")
        _respond(host, requested["interaction_id"], {"action": "deny", "feedback": "not now"})
        result = host.next_event("turn.finished")["result"]
        assert (result["status"], result["finish_reason"]) == ("stopped", "approval_denied")


def test_question_rejects_invalid_answers_and_keeps_waiting(tmp_path):
    with HostProcess(tmp_path, [QUESTION, {"text": "futures it is"}]) as host:
        host.open()
        host.call("turn.start", {"text": "ask me"})
        requested = host.next_event("interaction.requested")
        assert requested["kind"] == "question"
        (question,) = requested["request"]["questions"]
        assert question["text"] == "Which market?" and question["multiple"] is False
        futures = question["choices"][1]["id"]

        unknown = _respond(host, requested["interaction_id"], {"answers": {question["id"]: {"selected": ["9"]}}})
        assert _reason(unknown["error"]) == "invalid_params"
        two = {question["id"]: {"selected": [futures], "custom": "and stocks"}}
        assert _reason(_respond(host, requested["interaction_id"], {"answers": two})["error"]) == "invalid_params"
        assert host.call("session.get_state")["interaction"] == "question"

        answer = {"answers": {question["id"]: {"selected": [futures]}}}
        assert _respond(host, requested["interaction_id"], answer)["result"] == {}
        result = host.next_event("turn.finished")["result"]
        assert (result["status"], result["answer"]) == ("completed", "futures it is")
        assert any("Futures" in text for call in host.llm_calls()[1:] for text in call["texts"])


def test_canceled_question_stops_the_turn(tmp_path):
    with HostProcess(tmp_path, [QUESTION]) as host:
        host.open()
        host.call("turn.start", {"text": "ask me"})
        requested = host.next_event("interaction.requested")
        _respond(host, requested["interaction_id"], {"canceled": True})
        result = host.next_event("turn.finished")["result"]
        assert result["finish_reason"] == "question_unanswered"


def test_stop_ends_a_pending_interaction(tmp_path, execution_turn):
    with HostProcess(tmp_path, [execution_turn]) as host:
        host.open()
        host.call("turn.start", {"text": "run it"})
        requested = host.next_event("interaction.requested")
        assert host.call("turn.stop") == {"requested": True}

        resolved = host.next_event("interaction.resolved")
        assert (resolved["outcome"], resolved["reason"]) == ("canceled", "turn_ended")
        assert host.next_event("turn.finished")["result"]["finish_reason"] == "user_stop"
        late = _respond(host, requested["interaction_id"], {"action": "approve"})["error"]
        assert (_reason(late), late["data"]["outcome"]) == ("interaction_resolved", "canceled")


def test_close_ends_a_pending_interaction(tmp_path, execution_turn):
    with HostProcess(tmp_path, [execution_turn]) as host:
        host.open()
        host.call("turn.start", {"text": "run it"})
        host.next_event("interaction.requested")
        closed = host.call("session.close")

        resolved = host.next_event("interaction.resolved")
        assert (resolved["outcome"], resolved["reason"]) == ("canceled", "session_closing")
        assert host.next_event("turn.finished")["result"]["status"] == "stopped"
        assert closed["close_error"] is None and closed["saved"] is True
        assert host.wait_exit() == 0


def test_plan_review_revise_then_approve_in_one_turn(tmp_path):
    responses = [
        {"tools": [{"name": "write_plan", "args": {"content": PLAN_V1}}]},
        {"tools": [{"name": "exit_plan_mode", "args": {}}]},
        {"tools": [{"name": "write_plan", "args": {"content": PLAN_V2}}]},
        {"tools": [{"name": "exit_plan_mode", "args": {}}]},
        {"text": "executing approved plan"},
    ]
    with HostProcess(tmp_path, responses) as host:
        host.open()
        accepted = host.call("turn.start", {"text": "plan the data pipeline", "plan": True})
        assert accepted["trigger"] == "plan"
        assert host.call("session.get_state")["plan_mode"] is True

        first = host.next_event("interaction.requested")
        assert first["kind"] == "plan_review"
        assert first["request"]["plan"] == PLAN_V1 and first["request"]["path"]
        assert host.call("session.get_state")["interaction"] == "plan_review"
        missing_feedback = _respond(host, first["interaction_id"], {"action": "revise"})["error"]
        assert _reason(missing_feedback) == "invalid_params"
        _respond(host, first["interaction_id"], {"action": "revise", "feedback": "add retries"})

        second = host.next_event("interaction.requested")
        assert (second["kind"], second["request"]["plan"]) == ("plan_review", PLAN_V2)
        assert second["turn_id"] == first["turn_id"] == accepted["turn_id"]
        _respond(host, second["interaction_id"], {"action": "approve"})

        finished = host.next_event("turn.finished")
        result = finished["result"]
        assert (finished["turn_id"], result["status"], result["answer"]) == (
            accepted["turn_id"],
            "completed",
            "executing approved plan",
        )
        exits = [call for call in result["tool_calls"] if call["name"] == "exit_plan_mode"]
        assert [call["status"] for call in exits] == ["denied", "ok"]
        assert "add retries" in exits[0]["result_text"]
        assert host.call("session.get_state")["plan_mode"] is False


def test_rejected_plan_ends_the_turn(tmp_path):
    responses = [
        {"tools": [{"name": "write_plan", "args": {"content": PLAN_V1}}]},
        {"tools": [{"name": "exit_plan_mode", "args": {}}]},
    ]
    with HostProcess(tmp_path, responses) as host:
        host.open()
        host.call("turn.start", {"text": "plan", "plan": True})
        requested = host.next_event("interaction.requested")
        _respond(host, requested["interaction_id"], {"action": "reject"})
        result = host.next_event("turn.finished")["result"]
        assert (result["status"], result["finish_reason"]) == ("stopped", "approval_denied")
        assert host.call("session.get_state")["plan_mode"] is True
