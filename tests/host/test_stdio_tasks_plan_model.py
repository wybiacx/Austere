"""Real-subprocess contract: background tasks, leaving plan mode, model listing and switching."""

from __future__ import annotations

import json

from austere.host import protocol
from tests.helpers.execution_commands import EXECUTION_TOOL_NAME, python_arguments
from tests.helpers.host_process import HostProcess

PLAN = [
    {"tools": [{"name": "write_plan", "args": {"content": "# Plan\n\n1. Do it\n"}}]},
    {"tools": [{"name": "exit_plan_mode", "args": {}}]},
]


def _reason(error: dict) -> str:
    return error["data"]["reason"]


def _catalog(tmp_path) -> str:
    path = tmp_path / "app-settings.json"
    models = {
        "pro": {"model_name": "deepseek-v4-pro"},
        "small": {"model_name": "deepseek-v4-flash", "token_budget": 4000},
        "alt": {"model_name": "deepseek-v4-flash"},
    }
    providers = {"ds": {"preset": "deepseek", "api_key": "test-only", "models": models}}
    path.write_text(json.dumps({"providers": providers}), encoding="utf-8")
    return str(path)


def test_list_and_kill_a_background_task(tmp_path):
    args = python_arguments(tmp_path / "long job.py", "import time\ntime.sleep(30)\n", background=True)
    background = {"tools": [{"name": EXECUTION_TOOL_NAME, "args": args}]}
    with HostProcess(tmp_path, [background, {"text": "started it"}, {"text": "noted the kill"}]) as host:
        host.open({"approval": "auto"})
        host.call("turn.start", {"text": "start a long job"})
        started = host.next_event("task.started")
        assert (started["kind"], started["description"]) == ("shell", args["command"])
        first = host.next_event("turn.finished")
        assert first["result"]["answer"] == "started it"

        listed = host.call("task.list")
        assert protocol.validate(listed, protocol.TaskListResult) == []
        assert [(t["kind"], t["task_id"]) for t in listed["tasks"]] == [("shell", started["task_id"])]

        missing = host.call("task.kill", {"kind": "shell", "task_id": "no-such-task"})
        assert missing["status"] == "not_found"
        assert _reason(host.call_error("task.kill", {"kind": "gpu", "task_id": "x"})) == "invalid_params"

        killed = host.call("task.kill", {"kind": "shell", "task_id": started["task_id"]})
        assert killed["status"] == "killed"
        assert host.call("task.list")["tasks"] == []

        # The kill notice wakes the idle session; the agent learns about it in that turn.
        wake = host.next_event("turn.started", lambda e: e["turn_id"] != first["turn_id"])
        assert wake["trigger"] == "wake"
        finished = host.next_event("task.finished")
        assert (finished["task_id"], finished["reason"], finished["ended_by"], finished["turn_id"]) == (
            started["task_id"],
            "killed",
            "host",
            wake["turn_id"],
        )
        assert host.next_event("turn.finished")["result"]["answer"] == "noted the kill"


def test_task_commands_work_during_a_turn(tmp_path):
    gate = tmp_path / "gate"
    with HostProcess(tmp_path, [{"wait_file": str(gate), "text": "done"}]) as host:
        host.open()
        host.call("turn.start", {"text": "work"})
        host.next_event("turn.started")
        assert host.call("task.list") == {"tasks": []}
        assert host.call("task.kill", {"kind": "explore", "task_id": "x"})["status"] == "not_found"
        assert len(host.call("model.list")["models"]) >= 1
        assert _reason(host.call_error("plan.exit")) == "busy"
        assert _reason(host.call_error("model.set", {"provider": "deepseek", "model": "x"})) == "busy"
        gate.touch()
        assert host.next_event("turn.finished")["result"]["answer"] == "done"


def test_plan_exit_leaves_plan_mode_while_idle(tmp_path):
    with HostProcess(tmp_path, PLAN) as host:
        host.open()
        host.call("turn.start", {"text": "plan it", "plan": True})
        requested = host.next_event("interaction.requested")
        reject = {"interaction_id": requested["interaction_id"], "response": {"action": "reject"}}
        host.call("interaction.respond", reject)
        host.next_event("turn.finished")
        assert host.call("session.get_state")["plan_mode"] is True

        assert host.call("plan.exit") == {"exited": True}
        assert host.call("session.get_state")["plan_mode"] is False
        assert host.call("plan.exit") == {"exited": False}


def test_models_from_the_app_settings_file(tmp_path):
    with HostProcess(tmp_path, [{"text": "hello back"}, {"text": "still here"}]) as host:
        state = host.open({"provider": "ds", "settings_file": _catalog(tmp_path)})["state"]
        assert (state["provider"], state["model"]) == ("ds", "pro")

        models = host.call("model.list")["models"]
        assert protocol.validate({"models": models}, protocol.ModelListResult) == []
        listed = {(m["provider"], m["model"], m["current"]) for m in models}
        assert listed >= {("ds", "pro", True), ("ds", "small", False), ("ds", "alt", False)}
        assert "test-only" not in json.dumps(models)
        options = host.call("model.reasoning_options", {"provider": "ds", "model": "small"})
        assert protocol.validate(options, protocol.ReasoningOptions) == []
        assert options["options"][0] == "default"
        error = host.call_error("model.reasoning_options", {"provider": "ds", "model": "missing"})
        assert _reason(error) == "configuration_error"

        host.call("turn.start", {"text": "hello"})
        host.next_event("turn.finished")
        before = host.call("session.history")

        rejected = host.call("model.set", {"provider": "ds", "model": "small"})
        assert (rejected["status"], rejected["code"], rejected["model"]) == ("rejected", "context_budget", "pro")
        assert host.call("session.get_state")["model"] == "pro"
        assert host.call("session.history") == before
        assert _reason(host.call_error("model.set", {"provider": "ds", "model": "missing"})) == "configuration_error"

        unchanged = host.call("model.set", {"provider": "ds", "model": "pro"})
        assert unchanged["status"] == "unchanged"
        changed = host.call("model.set", {"provider": "ds", "model": "alt"})
        assert protocol.validate(changed, protocol.ModelSwitchResult) == []
        assert (changed["status"], changed["model"], changed["model_name"]) == ("changed", "alt", "deepseek-v4-flash")
        assert host.call("session.get_state")["model"] == "alt"
        host.call("turn.start", {"text": "again"})
        assert host.next_event("turn.finished")["result"]["answer"] == "still here"
