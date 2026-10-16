from __future__ import annotations

import asyncio
import inspect
import json
import sys
import threading
import time

import pytest

import austere
from austere.core.llm import LLMFactory, StreamChunk
from austere.core.tools.implementations.shell import background as shell_background
from austere.core.tools.implementations.subagent.contracts import SubagentOutcome
from tests.helpers.llm_messages import llm_text

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")


class _ScriptedLLM:
    """Each call takes the next step: a tool call (args may be a callable) or text.

    A step may name a ``gate`` the call waits on before answering.
    """

    def __init__(self, *steps):
        self.steps = list(steps)
        self.calls: list[list] = []
        self.tool_names: list[set[str]] = []
        self.tool_schemas: list[dict] = []
        self.entered = asyncio.Event()

    def push(self, *steps):
        self.steps.extend(steps)

    async def generate_stream(self, messages, tools=None):
        self.calls.append(list(messages))
        self.tool_schemas = [_function(tool) for tool in tools or []]
        self.tool_names.append({schema.get("name", "") for schema in self.tool_schemas})
        step = self.steps.pop(0) if self.steps else ("text", "done")
        gate = step[3] if len(step) > 3 else None
        if gate is not None:
            self.entered.set()
            await gate.wait()
        if step[0] == "tool":
            arguments = step[2]() if callable(step[2]) else step[2]
            yield StreamChunk(
                delta_type="tool_call",
                tool_index=0,
                tool_id=f"call-{len(self.calls)}",
                tool_name=step[1],
                tool_args=json.dumps(arguments),
            )
        else:
            yield StreamChunk(delta_type="text", text=step[1])
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    def saw(self, call: int, text: str) -> bool:
        return any(text in llm_text(message) for message in self.calls[call])


def _function(tool) -> dict:
    if isinstance(tool, dict):
        return tool.get("function", tool)
    return {"name": getattr(tool, "name", ""), "parameters": getattr(tool, "parameters", {})}


class _GatedExecutor:
    def __init__(self, status: str = "completed"):
        self.release = asyncio.Event()
        self.started = asyncio.Event()
        self.status = status

    async def __call__(self, request, *, on_event=None):
        self.started.set()
        await self.release.wait()
        return SubagentOutcome(status=self.status, answer=f"findings for {request.task}")


def _explore_args(summary: str = "map the code") -> dict:
    return {"task": "map the code", "expected_output": "anchors", "task_summary": summary}


def _install(monkeypatch, llm, executor=None) -> None:
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))
    if executor is not None:
        monkeypatch.setattr("austere.app.factory.build_subagent_spawn_executor", lambda **kwargs: executor)


def _config(tmp_path, **overrides):
    return austere.ClientConfig(
        provider="deepseek", workspace=tmp_path, run_store="memory", read_settings=False, **overrides
    )


async def _drain(stream) -> list:
    events = []
    async with stream as turn:
        async for event in turn:
            events.append(event)
    return events


def _of(events, cls):
    return [event for event in events if isinstance(event, cls)]


async def _approve(request):
    return austere.ApprovalDecision("approve")


@pytest.mark.asyncio
async def test_background_explore_is_off_by_default(monkeypatch, tmp_path):
    llm = _ScriptedLLM(("text", "hi"))
    _install(monkeypatch, llm, _GatedExecutor())

    async with austere.Client(_config(tmp_path)) as client:
        await client.ask("hello")
        assert client.background_tasks() == ()

    explore = next(schema for schema in llm.tool_schemas if schema.get("name") == "explore")
    assert "run_in_background" not in json.dumps(explore)
    assert "subagent_kill" not in llm.tool_names[0]


@pytest.mark.asyncio
async def test_one_shot_ask_rejects_background_explore(monkeypatch, tmp_path):
    _install(monkeypatch, _ScriptedLLM())
    with pytest.raises(austere.AustereConfigurationError, match="background_explore"):
        await austere.ask("hello", config=_config(tmp_path, background_explore=True))


@pytest.mark.asyncio
async def test_background_explore_is_listed_wakes_once_and_reports_completion(monkeypatch, tmp_path):
    executor = _GatedExecutor()
    llm = _ScriptedLLM(("tool", "explore", _explore_args()), ("text", "spawned"), ("text", "got it"))
    _install(monkeypatch, llm, executor)

    async with austere.Client(_config(tmp_path, background_explore=True)) as client:
        first = await _drain(client.stream("look around"))
        started = _of(first, austere.BackgroundTaskStarted)
        assert [(event.kind, event.description) for event in started] == [("explore", "map the code")]
        task_id = started[0].task_id
        await executor.started.wait()
        listed = client.background_tasks()
        assert [(task.kind, task.task_id, task.description) for task in listed] == [
            ("explore", task_id, "map the code")
        ]
        assert "subagent_kill" in llm.tool_names[0]

        executor.release.set()
        await asyncio.wait_for(client.wait_for_wake(), timeout=2)
        assert client.background_tasks() == ()
        woke = await _drain(client.wake_stream())
        with pytest.raises(austere.AustereStateError, match="No pending notification"):
            await client.wake()

    finished = _of(woke, austere.BackgroundTaskFinished)
    assert [(event.kind, event.task_id, event.reason, event.outcome) for event in finished] == [
        ("explore", task_id, "completed", "completed")
    ]
    assert finished[0].answer_uri == f"austere://subagent/{task_id}.md"
    assert llm.saw(2, "findings for map the code")


@pytest.mark.asyncio
async def test_host_kill_reports_each_outcome_and_notifies_the_agent(monkeypatch, tmp_path):
    executor = _GatedExecutor()
    llm = _ScriptedLLM(("tool", "explore", _explore_args()), ("text", "spawned"), ("text", "noted"))
    _install(monkeypatch, llm, executor)

    async with austere.Client(_config(tmp_path, background_explore=True)) as client:
        events = await _drain(client.stream("look around"))
        task_id = _of(events, austere.BackgroundTaskStarted)[0].task_id
        await executor.started.wait()

        killed = await client.kill_background_task("explore", task_id)
        again = await client.kill_background_task("explore", task_id)
        missing = await client.kill_background_task("shell", "nope")
        with pytest.raises(austere.AustereConfigurationError):
            await client.kill_background_task("subagent", task_id)

        await asyncio.wait_for(client.wait_for_wake(), timeout=2)
        woke = await _drain(client.wake_stream())

    assert (killed.status, again.status, missing.status) == ("killed", "already_finished", "not_found")
    finished = _of(woke, austere.BackgroundTaskFinished)
    assert [(event.kind, event.task_id, event.reason, event.ended_by) for event in finished] == [
        ("explore", task_id, "killed", "host")
    ]
    assert llm.saw(2, "killed by the user")


class _HonorsCancelLater:
    """Swallows every cancel until `honor` is set — teardown longer than the settle window."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.honor = False

    async def __call__(self, request, *, on_event=None):
        self.started.set()
        while True:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                if self.honor:
                    raise


@pytest.mark.asyncio
async def test_settling_host_kill_is_not_reported_finished_until_a_retry_confirms_it(monkeypatch, tmp_path):
    from austere.core.tools.implementations.subagent import background as subagent_background

    monkeypatch.setattr(subagent_background, "_KILL_SETTLE_SECONDS", 0.05)
    executor = _HonorsCancelLater()
    llm = _ScriptedLLM(("tool", "explore", _explore_args()), ("text", "spawned"), ("text", "noted"), ("text", "ok"))
    _install(monkeypatch, llm, executor)

    async with austere.Client(_config(tmp_path, background_explore=True)) as client:
        events = await _drain(client.stream("look around"))
        task_id = _of(events, austere.BackgroundTaskStarted)[0].task_id
        await executor.started.wait()

        settling = await client.kill_background_task("explore", task_id)
        await asyncio.wait_for(client.wait_for_wake(), timeout=2)
        first_wake = await _drain(client.wake_stream())
        still_listed = [task.task_id for task in client.background_tasks()]

        executor.honor = True
        confirmed = await client.kill_background_task("explore", task_id)
        await asyncio.wait_for(client.wait_for_wake(), timeout=2)
        second_wake = await _drain(client.wake_stream())

    # The agent learns of the kill right away, but the task has not ended:
    # no finished event while it is still listed as running.
    assert settling.status == "terminating"
    assert _of(first_wake, austere.BackgroundTaskFinished) == []
    assert still_listed == [task_id]
    assert confirmed.status == "killed"
    finished = _of(second_wake, austere.BackgroundTaskFinished)
    assert [(event.kind, event.task_id, event.reason, event.ended_by) for event in finished] == [
        ("explore", task_id, "killed", "host")
    ]


@pytest.mark.asyncio
async def test_host_kill_is_allowed_mid_turn(monkeypatch, tmp_path):
    executor = _GatedExecutor()
    gate = asyncio.Event()
    llm = _ScriptedLLM(("tool", "explore", _explore_args()), ("text", "waiting", None, gate))
    _install(monkeypatch, llm, executor)

    async with austere.Client(_config(tmp_path, background_explore=True)) as client:
        turn = asyncio.create_task(client.ask("look around"))
        await llm.entered.wait()
        [task] = client.background_tasks()
        result = await client.kill_background_task("explore", task.task_id)
        assert client.status().state == "running"
        gate.set()
        await turn
        assert client.status().wake_pending is True

    assert result.status == "killed"


@posix_only
@pytest.mark.asyncio
async def test_agent_kill_and_observed_exit_finish_shell_tasks(monkeypatch, tmp_path):
    llm = _ScriptedLLM(
        ("tool", "bash", {"command": "sleep 30", "explanation": "long", "run_in_background": True}),
        ("text", "started"),
    )
    _install(monkeypatch, llm)

    async with austere.Client(_config(tmp_path), on_approval=_approve) as client:
        first = await _drain(client.stream("start it"))
        [started] = _of(first, austere.BackgroundTaskStarted)
        assert (started.kind, started.description) == ("shell", "sleep 30")
        assert [task.task_id for task in client.background_tasks()] == [started.task_id]

        llm.push(("tool", "bash_kill", {"task_id": started.task_id}), ("text", "stopped"))
        second = await _drain(client.stream("stop it"))

        llm.push(
            ("tool", "bash", {"command": "sleep 0.3", "explanation": "short", "run_in_background": True}),
            ("tool", "bash_output", lambda: {"task_id": client.background_tasks()[0].task_id, "wait": 10}),
            ("text", "finished"),
        )
        third = await _drain(client.stream("run a short one"))

    killed = _of(second, austere.BackgroundTaskFinished)
    assert [(event.kind, event.task_id, event.reason, event.ended_by) for event in killed] == [
        ("shell", started.task_id, "killed", "agent")
    ]
    [short] = _of(third, austere.BackgroundTaskStarted)
    exited = _of(third, austere.BackgroundTaskFinished)
    assert [(event.task_id, event.reason, event.exit_code) for event in exited] == [(short.task_id, "exited", 0)]


@posix_only
@pytest.mark.asyncio
async def test_a_shell_end_is_reported_once_across_rereads_and_a_cleanup_kill(monkeypatch, tmp_path):
    llm = _ScriptedLLM(
        ("tool", "bash", {"command": "sleep 0.3", "explanation": "short", "run_in_background": True}),
        ("tool", "bash_output", lambda: {"task_id": client.background_tasks()[0].task_id, "wait": 10}),
        ("text", "finished"),
    )
    _install(monkeypatch, llm)

    async with austere.Client(_config(tmp_path), on_approval=_approve) as client:
        first = await _drain(client.stream("run it"))
        [started] = _of(first, austere.BackgroundTaskStarted)
        llm.push(
            ("tool", "bash_output", {"task_id": started.task_id}),
            ("tool", "bash_kill", {"task_id": started.task_id}),
            ("text", "cleaned up"),
        )
        second = await _drain(client.stream("read it again, then clean up"))

    completed = [event.tool_call.name for event in _of(second, austere.ToolCompleted)]
    assert completed == ["bash_output", "bash_kill"]
    finished = _of(first + second, austere.BackgroundTaskFinished)
    assert [(event.task_id, event.reason, event.ended_by) for event in finished] == [(started.task_id, "exited", "")]


@posix_only
@pytest.mark.asyncio
async def test_close_terminates_only_this_clients_shell_tasks(monkeypatch, tmp_path):
    llm = _ScriptedLLM(
        ("tool", "bash", {"command": "sleep 30", "explanation": "long", "run_in_background": True}),
        ("text", "started"),
    )
    _install(monkeypatch, llm)

    async with austere.Client(_config(tmp_path), on_approval=_approve) as client:
        events = await _drain(client.stream("start it"))
        task_id = _of(events, austere.BackgroundTaskStarted)[0].task_id
        proc = next(
            registry.tasks[task_id].proc for registry in shell_background._REGISTRIES if task_id in registry.tasks
        )
        assert proc.poll() is None

    assert proc.wait(timeout=5) is not None
    assert all(task_id not in registry.tasks for registry in shell_background._REGISTRIES)


@posix_only
@pytest.mark.asyncio
# 0.5s stretches the kill's full-log snapshot (what a large log costs), so the
# read sees the process dead while the task is still registered.
@pytest.mark.parametrize("snapshot_delay", [0.0, 0.5])
async def test_host_kill_during_an_agent_output_wait_is_reported_once_as_host(monkeypatch, tmp_path, snapshot_delay):
    original = shell_background._read_new_chunk

    def snapshot(task, offset, *, flush_partial=False, diagnostics=None):
        if inspect.stack()[1].function == "kill_task_for_user":
            time.sleep(snapshot_delay)
        return original(task, offset, flush_partial=flush_partial, diagnostics=diagnostics)

    monkeypatch.setattr(shell_background, "_read_new_chunk", snapshot)
    llm = _ScriptedLLM(
        ("tool", "bash", {"command": "sleep 30", "explanation": "long", "run_in_background": True}),
        ("tool", "bash_output", lambda: {"task_id": client.background_tasks()[0].task_id, "wait": 10}),
        ("text", "done"),
    )
    _install(monkeypatch, llm)

    async with austere.Client(_config(tmp_path), on_approval=_approve) as client:
        turn = asyncio.create_task(_drain(client.stream("start and watch it")))
        while len(llm.calls) < 2:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.3)  # bash_output is now blocked in its wait
        [task] = client.background_tasks()
        killed = await client.kill_background_task("shell", task.task_id)
        events = await turn
        # The kill already returned, so its notice is stashed: either the turn
        # delivered it, or it waits for a wake turn. Drain that too so a
        # duplicate end could not hide.
        if client.status().wake_pending:
            events += await _drain(client.wake_stream())

    assert killed.status == "killed"
    [read] = [e.tool_call for e in _of(events, austere.ToolCompleted) if e.tool_call.name == "bash_output"]
    assert "terminated by the user" in read.result_text
    finished = _of(events, austere.BackgroundTaskFinished)
    assert [(event.task_id, event.reason, event.ended_by) for event in finished] == [(task.task_id, "killed", "host")]


@pytest.mark.asyncio
async def test_a_new_run_does_not_list_the_previous_runs_explorations(monkeypatch, tmp_path):
    executor = _GatedExecutor()
    llm = _ScriptedLLM(("tool", "explore", _explore_args()), ("text", "spawned"))
    _install(monkeypatch, llm, executor)

    async with austere.Client(_config(tmp_path, background_explore=True)) as client:
        await client.ask("look around")
        await executor.started.wait()
        [old] = client.background_tasks()
        await client.new_run()
        listed = client.background_tasks()
        killed = await client.kill_background_task("explore", old.task_id)

    assert listed == ()
    assert killed.status == "not_found"


@posix_only
@pytest.mark.asyncio
async def test_host_kill_inside_an_agent_kill_is_reported_once_as_host(monkeypatch, tmp_path):
    from austere.core.tools.implementations.shell import posix as bash_server

    entered, release = threading.Event(), threading.Event()
    original = bash_server._wait_after_terminate

    def held_wait(proc):
        # The agent's kill has signalled; hold it before its own pop.
        entered.set()
        release.wait(5)
        return original(proc)

    monkeypatch.setattr(bash_server, "_wait_after_terminate", held_wait)
    target: dict[str, str] = {}

    def kill_args():
        target["task_id"] = client.background_tasks()[0].task_id
        return dict(target)

    llm = _ScriptedLLM(
        ("tool", "bash", {"command": "sleep 30", "explanation": "long", "run_in_background": True}),
        ("tool", "bash_kill", kill_args),
        ("text", "done"),
    )
    _install(monkeypatch, llm)

    async with austere.Client(_config(tmp_path), on_approval=_approve) as client:
        turn = asyncio.create_task(_drain(client.stream("start then stop it")))
        while len(llm.calls) < 2:
            await asyncio.sleep(0.01)
        assert await asyncio.to_thread(entered.wait, 5)
        task_id = target["task_id"]
        host = await client.kill_background_task("shell", task_id)
        release.set()
        events = await turn
        if client.status().wake_pending:
            events += await _drain(client.wake_stream())

    [kill_call] = [e.tool_call for e in _of(events, austere.ToolCompleted) if e.tool_call.name == "bash_kill"]
    # Whoever actually ended it claims it, exactly once: the host when its kill
    # found the process alive, else the agent whose signal already landed.
    finished = _of(events, austere.BackgroundTaskFinished)
    if host.status == "killed":
        assert "terminated by the user" in kill_call.result_text
        expected = "host"
    else:
        assert host.status == "already_finished"
        assert kill_call.result_text.startswith(f"[killed background task '{task_id}'")
        expected = "agent"
    assert [(event.task_id, event.reason, event.ended_by) for event in finished] == [(task_id, "killed", expected)]
