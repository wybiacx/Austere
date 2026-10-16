"""Real-subprocess contract: turns, event mapping, busy, stop, errors, attachments, runs and stdin EOF."""

from __future__ import annotations

from austere.host import protocol
from tests.helpers.execution_commands import EXECUTION_TOOL_NAME, python_arguments
from tests.helpers.host_process import HostProcess

PNG_1X1 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="


def _reason(error: dict) -> str:
    return error["data"]["reason"]


def _turn_methods(host: HostProcess, turn_id: str) -> list[str]:
    return [m["method"] for m in host.messages if m.get("params", {}).get("turn_id") == turn_id]


def test_typical_turn_streams_events_then_finishes(tmp_path):
    with HostProcess(tmp_path, [{"chunks": ["Hel", "lo"]}]) as host:
        host.open()
        request_id = host.request("turn.start", {"text": "say hello"})
        accepted = host.response(request_id)["result"]
        finished = host.next_event("turn.finished")

        assert accepted["trigger"] == "message"
        assert protocol.validate(accepted, protocol.TurnAccepted) == []
        response_index = next(i for i, m in enumerate(host.messages) if m.get("id") == request_id)
        started_index = next(i for i, m in enumerate(host.messages) if m.get("method") == "turn.started")
        assert response_index < started_index

        methods = _turn_methods(host, accepted["turn_id"])
        assert methods[0] == "turn.started" and methods[-1] == "turn.finished"
        assert "text.delta" in methods and "message.completed" in methods
        text = "".join(e["text"] for e in host.events("text.delta"))
        assert text == "Hello"
        for message in host.messages:
            if message.get("method") in protocol.EVENTS:
                assert protocol.validate(message["params"], protocol.EVENTS[message["method"]]) == []
                if message["method"] != "host.ready":
                    assert message["params"]["session_id"] == "sess-1"

        result = finished["result"]
        assert (result["status"], result["finish_reason"], result["answer"]) == ("completed", "final_answer", "Hello")
        assert finished["turn_id"] == accepted["turn_id"]
        history = host.call("session.history")
        assert [m["role"] for m in history["messages"]] == ["user", "assistant"]
        assert host.call("session.close")["saved"] is True
        assert host.wait_exit() == 0


def test_tool_turn_maps_tool_events(tmp_path):
    args = python_arguments(tmp_path / "tool output.py", "print('tool-out')")
    responses = [{"tools": [{"name": EXECUTION_TOOL_NAME, "args": args}]}]
    with HostProcess(tmp_path, [*responses, {"text": "ran it"}]) as host:
        host.open({"approval": "auto"})
        host.call("turn.start", {"text": "run echo"})
        finished = host.next_event("turn.finished")

        started = host.next_event("tool.started")
        completed = host.next_event("tool.completed")
        assert started["name"] == EXECUTION_TOOL_NAME and started["arguments"]["command"] == args["command"]
        assert completed["tool_call"]["id"] == started["tool_call_id"]
        assert "tool-out" in completed["tool_call"]["result_text"]
        assert finished["result"]["answer"] == "ran it"


def test_busy_stop_and_next_turn(tmp_path):
    gate = tmp_path / "gate"
    with HostProcess(tmp_path, [{"wait_file": str(gate), "text": "late"}, {"text": "second"}]) as host:
        host.open()
        first = host.call("turn.start", {"text": "work"})
        host.next_event("turn.started")

        busy = host.call_error("turn.start", {"text": "again"})
        assert _reason(busy) == "busy" and busy["data"]["busy_with"] == "turn"
        assert _reason(host.call_error("turn.resume")) == "busy"
        assert _reason(host.call_error("session.history")) == "busy"
        assert _reason(host.call_error("session.save_run")) == "busy"
        state = host.call("session.get_state")
        assert (state["state"], state["turn_id"], state["turn_trigger"]) == ("running", first["turn_id"], "message")

        assert host.call("turn.stop") == {"requested": True}
        finished = host.next_event("turn.finished")
        assert (finished["result"]["status"], finished["result"]["finish_reason"]) == ("stopped", "user_stop")
        assert host.call("turn.stop") == {"requested": False}

        host.call("turn.start", {"text": "next"})
        assert host.next_event("turn.finished")["result"]["answer"] == "second"


def test_model_failure_finishes_the_turn_with_an_error(tmp_path):
    with HostProcess(tmp_path, [{"raise": "model exploded"}, {"text": "recovered"}]) as host:
        host.open({"retry_delays": [0.01]})
        host.call("turn.start", {"text": "fail"})
        result = host.next_event("turn.finished")["result"]
        assert result["status"] == "error"
        assert result["error"] is not None and result["error"]["code"]

        host.call("turn.start", {"text": "again"})
        assert host.next_event("turn.finished")["result"]["answer"] == "recovered"


def test_turn_parameter_errors(tmp_path):
    with HostProcess(tmp_path) as host:
        host.open()
        bad = [{"data_base64": "***", "mime_type": "image/png"}]
        assert _reason(host.call_error("turn.start", {"text": "x", "attachments": bad})) == "invalid_params"
        not_image = [{"data_base64": PNG_1X1, "mime_type": "text/plain"}]
        assert _reason(host.call_error("turn.start", {"text": "x", "attachments": not_image})) == "invalid_params"
        empty_label = [{"label": " ", "content": "c"}]
        assert _reason(host.call_error("turn.start", {"text": "x", "context": empty_label})) == "configuration_error"
        assert _reason(host.call_error("turn.start", {"text": " ", "plan": True})) == "configuration_error"
        assert _reason(host.call_error("turn.start", {"text": "x", "timeout": -1})) == "configuration_error"
        assert _reason(host.call_error("turn.resume")) == "state_error"
        assert host.call("session.get_state")["state"] == "idle"


def test_attachments_and_context_reach_history(tmp_path):
    image = tmp_path / "pic.png"
    image.write_bytes(__import__("base64").b64decode(PNG_1X1))
    with HostProcess(tmp_path, [{"text": "seen"}, {"text": "never"}]) as host:
        host.open()
        attachments = [{"path": str(image)}, {"data_base64": PNG_1X1, "mime_type": "image/png", "name": "clip.png"}]
        context = [{"label": "Strategy", "content": "momentum v2", "ref": "strategy:7"}]
        host.call("turn.start", {"text": "look", "attachments": attachments, "context": context})
        assert host.next_event("turn.finished")["result"]["status"] == "completed"
        user = host.call("session.history")["messages"][0]
        assert len(user["attachments"]) == 2
        assert user["context"] == context

        host.call("turn.start", {"text": "missing", "attachments": [{"path": str(tmp_path / "nope.png")}]})
        result = host.next_event("turn.finished")["result"]
        assert result["status"] == "error"


def test_resume_continues_a_paused_run(tmp_path):
    tool = {"tools": [{"name": "bash", "args": {"command": "echo step", "explanation": "step"}}]}
    with HostProcess(tmp_path, [tool, {"text": "finished after resume"}]) as host:
        host.open({"approval": "auto", "max_steps": 2})
        host.call("turn.start", {"text": "go"})
        paused = host.next_event("turn.finished")["result"]
        assert (paused["status"], paused["finish_reason"], paused["can_resume"]) == ("paused", "step_limit", True)

        # max_steps bounds every execution (each graph node is a step), so resuming advances a few steps at a time.
        results = []
        for _ in range(5):
            accepted = host.call("turn.resume")
            assert accepted["trigger"] == "resume"
            started = host.next_event("turn.started", lambda e, turn_id=accepted["turn_id"]: e["turn_id"] == turn_id)
            assert started["trigger"] == "resume"
            results.append(host.next_event("turn.finished")["result"])
            if results[-1]["status"] != "paused":
                break
        assert (results[-1]["status"], results[-1]["answer"]) == ("completed", "finished after resume")
        assert host.call("session.get_state")["can_resume"] is False


def test_run_commands_switch_and_reload_runs(tmp_path):
    with HostProcess(tmp_path, [{"text": "first answer"}]) as host:
        host.open()
        host.call("turn.start", {"text": "remember this"})
        host.next_event("turn.finished")
        saved = host.call("session.save_run")
        assert protocol.validate(saved, protocol.RunResult) == []
        first_run = saved["session"]["run_id"]

        fresh = host.call("session.new_run")
        assert fresh["session"]["run_id"] != first_run
        assert host.call("session.history")["messages"] == []

        loaded = host.call("session.load_run", {"run_id": first_run})
        assert loaded["session"]["run_id"] == first_run and loaded["recovery"] is None
        assert host.call("session.get_state")["run_id"] == first_run
        assert [m["content"] for m in host.call("session.history")["messages"]] == ["remember this", "first answer"]
        assert _reason(host.call_error("session.load_run", {"run_id": "missing-run"})) == "run_not_found"


def test_stdin_eof_during_a_turn_stops_saves_and_exits(tmp_path):
    gate = tmp_path / "never"
    with HostProcess(tmp_path, [{"wait_file": str(gate)}]) as host:
        host.open()
        accepted = host.call("turn.start", {"text": "long running work"})
        host.next_event("turn.started")
        host.close_stdin()
        assert host.wait_exit() == 0
        finished = host.events("turn.finished")
        assert [e["result"]["finish_reason"] for e in finished] == ["user_stop"]

    with HostProcess(tmp_path) as reopened:
        opened = reopened.open(run_id=accepted["run_id"])
        assert opened["session"]["run_id"] == accepted["run_id"]
        contents = [m["content"] for m in reopened.call("session.history")["messages"]]
        assert contents[0] == "long running work"
        reopened.call("session.close")
        assert reopened.wait_exit() == 0
