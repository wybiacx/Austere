"""Real-subprocess contract: session.history rebuilds the tool calls a reopened frontend saw live."""

from __future__ import annotations

from austere.host import protocol
from tests.helpers.execution_commands import EXECUTION_TOOL_NAME, python_arguments
from tests.helpers.host_process import HostProcess


def _run_turn(host: HostProcess, text: str, action: str) -> dict:
    """Run one turn, answering every interaction with ``action``; return turn.finished params."""
    host.call("turn.start", {"text": text})
    while True:
        method, params = host.next_event_of({"interaction.requested", "turn.finished"})
        if method == "turn.finished":
            return params
        reply = {"interaction_id": params["interaction_id"], "response": {"action": action}}
        assert "error" not in host.response(host.request("interaction.respond", reply))


def _live_timeline(host: HostProcess) -> list[tuple]:
    """Assistant messages and completed tool calls in delivery order."""
    timeline = []
    for message in host.messages:
        params = message.get("params", {})
        if message.get("method") == "message.completed":
            timeline.append(("message", params["message_id"]))
        elif message.get("method") == "tool.completed":
            timeline.append(("tool", params["step_id"], params["tool_call"]["id"]))
    return timeline


def _history_timeline(messages: list[dict]) -> list[tuple]:
    timeline = []
    for message in messages:
        if message["role"] != "assistant":
            continue
        timeline.append(("message", message["id"]))
        timeline.extend(("tool", call["step_id"], call["id"]) for call in message["tool_calls"])
    return timeline


def test_reopened_history_matches_live_tool_events(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    notes = workspace / "notes.txt"
    notes.write_text("alpha\n", encoding="utf-8")
    first = python_arguments(tmp_path / "first.py", "print('one')")
    second = python_arguments(tmp_path / "second.py", "print('two')")
    responses = [
        # Turn A: two tool steps, the first with text and two calls.
        {
            "text": "checking",
            "tools": [
                {"name": EXECUTION_TOOL_NAME, "args": first},
                {"name": "read_file", "args": {"file_path": str(notes)}},
            ],
        },
        {"tools": [{"name": EXECUTION_TOOL_NAME, "args": second}]},
        {"text": "all done"},
        # Turn B: approval denied.
        {"tools": [{"name": "write_file", "args": {"file_path": str(workspace / "new.txt"), "content": "x"}}]},
        # Turn C: the tool fails, then the model answers.
        {
            "tools": [
                {"name": "update_file", "args": {"file_path": str(notes), "old_string": "missing", "new_string": "y"}}
            ]
        },
        {"text": "could not edit"},
    ]
    with HostProcess(tmp_path, responses) as host:
        host.open()
        turn_a = _run_turn(host, "inspect", "approve")
        turn_b = _run_turn(host, "write it", "deny")
        turn_c = _run_turn(host, "edit it", "approve")
        run_id = turn_a["run_id"]

        live_calls = {(e["step_id"], e["tool_call"]["id"]): e["tool_call"] for e in host.events("tool.completed")}
        live_timeline = _live_timeline(host)
        live_history = host.call("session.history")
        for event in host.events("message.completed"):
            assert all(call["status"] == "" for call in event["message"]["tool_calls"])
        assert host.call("session.close")["saved"] is True
        assert host.wait_exit() == 0

    assert [t["result"]["finish_reason"] for t in (turn_a, turn_b, turn_c)] == [
        "final_answer",
        "approval_denied",
        "final_answer",
    ]

    with HostProcess(tmp_path) as reopened:
        reopened.open(run_id=run_id)
        history = reopened.call("session.history")
        reopened.call("session.close")
        assert reopened.wait_exit() == 0

    assert protocol.validate(history, protocol.HistoryResult) == []
    assert (history["messages"], history["artifacts"]) == (live_history["messages"], live_history["artifacts"])
    messages = history["messages"]
    assert _history_timeline(messages) == live_timeline
    calls = [call for message in messages for call in message["tool_calls"]]
    assert {(call["step_id"], call["id"]): call for call in calls} == live_calls
    assert [(call["name"], call["status"]) for call in calls] == [
        (EXECUTION_TOOL_NAME, "ok"),
        ("read_file", "ok"),
        (EXECUTION_TOOL_NAME, "ok"),
        ("write_file", "denied"),
        ("update_file", "error"),
    ]
    assert "one" in calls[0]["result_text"] and "alpha" in calls[1]["result_text"]
    assert calls[4]["error"]
    assert [m["content"] for m in messages if m["role"] == "assistant"] == [
        "checking",
        "",
        "all done",
        "",
        "",
        "could not edit",
    ]

    # turn.finished carries the same projection, scoped to its turn.
    finished = [m for t in (turn_a, turn_b, turn_c) for m in t["result"]["messages"]]
    assert finished == messages
    assert [c for t in (turn_a, turn_b, turn_c) for c in t["result"]["tool_calls"]] == calls
