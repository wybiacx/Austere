from __future__ import annotations

import asyncio
import contextlib

import pytest

from austere.app.session import AgentSession
from austere.core.runtime.event import EventKind
from austere.core.runtime.plan import is_plan_active
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.implementations.shell import background as shell_background
from austere.core.tools.implementations.shell.background import UserKillResult
from austere.core.tools.implementations.subagent import SubagentRequest
from austere.core.tools.implementations.subagent.background import SubagentTaskRegistry
from tests.helpers.llm_messages import llm_text
from tests.helpers.runtime_background_reminders import _install_background_exits, _task_exit
from tests.helpers.runtime_reminder_tools import inject_tool_batch
from tests.helpers.runtime_reminders import _runtime
from tests.helpers.runtime_subagent_reminders import _append_spawn_result, _install_subagent_completions, _sub_outcome

TASK_ID = "abc123def456"


def _install_shell_kill(monkeypatch, result: UserKillResult) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []

    def fake_kill(task_id: str, *, caller_run_id: str) -> UserKillResult:
        calls.append((task_id, caller_run_id))
        return result

    monkeypatch.setattr(shell_background, "kill_task_for_user", fake_kill)
    return calls


def _reminder_texts(runtime) -> list[str]:
    return [llm_text(item.content) for item in runtime.history.items() if item.metadata.runtime_reminder]


def _killed_events(run):
    return [event for event in run.events if event.kind is EventKind.BACKGROUND_TASK_KILLED]


class _GatedExecutor:
    """Fake executor whose completion the test controls via an event."""

    def __init__(self) -> None:
        self.release = asyncio.Event()

    async def __call__(self, request, *, on_event=None):
        await self.release.wait()
        return _sub_outcome()


def _spawn_running_subagent(runtime) -> str:
    registry = SubagentTaskRegistry(
        executor=_GatedExecutor(),
        output_store=runtime.subagent_output_store,
        max_concurrent=4,
    )
    runtime.resources.subagent_registry = registry
    task_id = registry.spawn(
        SubagentRequest(task="map the code", expected_output="anchors"),
        owner_run_id=runtime.run.id,
        task_brief="map the code",
    )
    assert task_id is not None
    return task_id


@pytest.mark.asyncio
async def test_shell_kill_persists_output_and_injects_reminder(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    calls = _install_shell_kill(
        monkeypatch,
        UserKillResult(
            status="killed",
            command="npm run watch",
            exit_code=-9,
            log_text="build output tail",
            explanation="watch the frontend build",
        ),
    )

    outcome = await runtime.kill_background_task("shell", TASK_ID)

    assert outcome.status == "ok"
    assert calls == [(TASK_ID, runtime.run.id)]
    [notice] = runtime.notices.user_kills.values()
    assert notice.uri.startswith("austere://tool-output/bash-killed-")
    assert notice.inline_tail == ""
    # persist-then-stash: the URI in the notice must already resolve.
    filename = notice.uri.removeprefix("austere://tool-output/")
    path = runtime.tool_output_store.resolve_output_path(runtime.run.id, filename)
    assert path.read_text(encoding="utf-8") == "build output tail"

    runtime.begin_turn("hello")

    reminder_text = _reminder_texts(runtime)[-1]
    assert "background bash task 'abc123def456' (command: npm run watch) was killed by the user" in reminder_text
    assert notice.uri in reminder_text
    assert "deliberate user action, not a failure" in reminder_text
    [event] = _killed_events(runtime.run)
    [payload] = event.payload["tasks"]
    # The model-facing reminder quotes the command; the display payload also
    # carries the explanation, which is what the kill bubble renders.
    assert payload == {
        "kind": "shell",
        "task_id": TASK_ID,
        "label": "npm run watch",
        "explanation": "watch the frontend build",
        "uri": notice.uri,
        "exit_code": -9,
        "settling": False,
    }

    # Drained exactly once: the second turn injects no further kill notice.
    reminder_count = len(_reminder_texts(runtime))
    runtime.begin_turn("again")
    assert len(_reminder_texts(runtime)) == reminder_count
    assert runtime.notices.user_kills == {}


@pytest.mark.asyncio
async def test_shell_kill_without_store_inlines_the_tail(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    runtime.resources.tool_output_store = None
    _install_shell_kill(
        monkeypatch,
        UserKillResult(status="killed", command="sleep 30", exit_code=-9, log_text="x" * 5000),
    )

    outcome = await runtime.kill_background_task("shell", TASK_ID)

    assert outcome.status == "ok"
    [notice] = runtime.notices.user_kills.values()
    assert notice.uri == ""
    assert notice.inline_tail == "x" * 2048

    runtime.begin_turn("hello")
    reminder_text = _reminder_texts(runtime)[-1]
    assert "Tail of its output:" in reminder_text
    assert "x" * 2048 in reminder_text


@pytest.mark.asyncio
async def test_shell_kill_of_exited_task_is_a_noop_that_spares_the_completion(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _install_shell_kill(
        monkeypatch,
        UserKillResult(status="already_exited", command="echo done", exit_code=0),
    )

    outcome = await runtime.kill_background_task("shell", TASK_ID)

    # The completion notification owns the exit story; no kill notice.
    assert outcome.status == "noop"
    assert "completion notification is on the way" in outcome.message
    assert runtime.notices.user_kills == {}


@pytest.mark.asyncio
async def test_shell_kill_unknown_task(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _install_shell_kill(monkeypatch, UserKillResult(status="not_found"))

    outcome = await runtime.kill_background_task("shell", TASK_ID)

    assert outcome.status == "not_found"
    assert runtime.notices.user_kills == {}


@pytest.mark.asyncio
async def test_subagent_kill_stashes_the_lost_scan_marker(tmp_path):
    runtime = _runtime(tmp_path)
    task_id = _spawn_running_subagent(runtime)
    await asyncio.sleep(0)  # let the task reach its first await before the cancel

    outcome = await runtime.kill_background_task("subagent", task_id)

    assert outcome.status == "ok"
    assert runtime.subagent_registry.tasks[task_id].status == "killed"

    runtime.begin_turn("hello")

    reminder_text = _reminder_texts(runtime)[-1]
    assert f"[killed subagent task '{task_id}']" in reminder_text
    assert "(map the code)" in reminder_text
    assert "partial findings were not preserved" in reminder_text
    # The marker must satisfy the resume-time lost-subagent resolution scan,
    # or a restart would misreport the killed task as lost.
    from austere.app.runtime.reminders import _SUBAGENT_RESOLVED_RES

    assert any(task_id in regex.findall(reminder_text) for regex in _SUBAGENT_RESOLVED_RES)
    [event] = _killed_events(runtime.run)
    [payload] = event.payload["tasks"]
    assert payload["kind"] == "subagent"
    assert payload["task_id"] == task_id


@pytest.mark.asyncio
async def test_settling_subagent_kill_points_at_the_possible_answer(tmp_path, monkeypatch):
    # The settling branch means the executor did NOT honor the cancel within
    # the settle window. If it completes anyway, the registry's _finish still
    # writes the answer file (then silently sheds the moot outcome) — so the
    # kill reminder must point at the URI instead of flatly claiming nothing
    # was preserved.
    import austere.core.tools.implementations.subagent.background as subagent_background_module

    monkeypatch.setattr(subagent_background_module, "_KILL_SETTLE_SECONDS", 0.05)

    class _Stubborn:
        def __init__(self) -> None:
            self.release = asyncio.Event()

        async def __call__(self, request, *, on_event=None):
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.Event().wait()
            await self.release.wait()
            return _sub_outcome("late but real")

    runtime = _runtime(tmp_path)
    stubborn = _Stubborn()
    registry = SubagentTaskRegistry(
        executor=stubborn,
        output_store=runtime.subagent_output_store,
        max_concurrent=4,
    )
    runtime.resources.subagent_registry = registry
    task_id = registry.spawn(
        SubagentRequest(task="map the code", expected_output="anchors"),
        owner_run_id=runtime.run.id,
        task_brief="map the code",
    )
    await asyncio.sleep(0)

    outcome = await runtime.kill_background_task("subagent", task_id)
    assert outcome.status == "ok"
    assert "still terminating" in outcome.message
    # Observers (the SDK) must not report this unconfirmed kill as finished.
    assert runtime.notices.user_kills[("subagent", task_id)].settling is True

    # The swallowed cancel later completes: the answer file lands silently.
    stubborn.release.set()
    await registry.tasks[task_id].handle
    assert runtime.subagent_output_store.exists(runtime.run.id, f"{task_id}.md")

    runtime.begin_turn("hello")

    reminder_text = _reminder_texts(runtime)[-1]
    assert f"[killed subagent task '{task_id}']" in reminder_text
    assert f"austere://subagent/{task_id}.md" in reminder_text
    assert "were not preserved" not in reminder_text


@pytest.mark.asyncio
async def test_subagent_kill_of_completed_task_spares_the_completion(tmp_path):
    runtime = _runtime(tmp_path)
    registry = _install_subagent_completions(runtime, ("aaaabbbbcccc", "recon", _sub_outcome()))

    outcome = await runtime.kill_background_task("subagent", "aaaabbbbcccc")

    assert outcome.status == "noop"
    assert runtime.notices.user_kills == {}
    assert registry.tasks["aaaabbbbcccc"].notified is False

    runtime.begin_turn("hello")
    reminder_text = "\n".join(_reminder_texts(runtime))
    # The completion reminder flows untouched; no kill notice claims it.
    assert "subagent task 'aaaabbbbcccc' (recon) finished" in reminder_text
    assert "killed by the user" not in reminder_text


@pytest.mark.asyncio
async def test_subagent_kill_without_registry(tmp_path):
    runtime = _runtime(tmp_path)
    assert runtime.subagent_registry is None

    outcome = await runtime.kill_background_task("subagent", "aaaabbbbcccc")

    assert outcome.status == "not_found"


@pytest.mark.asyncio
async def test_tool_channel_drains_the_kill_notice_once(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    _install_shell_kill(monkeypatch, UserKillResult(status="killed", command="sleep 30", exit_code=-9))
    await runtime.kill_background_task("shell", TASK_ID)
    observation = ToolObservation(
        tool_call_id="c1",
        tool_name="read_file",
        arguments={},
        result=ToolResult(status="ok", text="done"),
    )

    # Collecting alone only peeks: nothing is consumed until injected.
    runtime.collect_tool_reminders([observation])
    assert runtime.notices.user_kills

    first = inject_tool_batch(runtime, [observation])
    second = inject_tool_batch(runtime, [observation])

    assert any(reminder.name == "background_task_user_killed" for reminder in first)
    assert not any(reminder.name == "background_task_user_killed" for reminder in second)
    assert runtime.notices.user_kills == {}


@pytest.mark.asyncio
async def test_plan_mode_delivers_the_kill_notice(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    _install_shell_kill(monkeypatch, UserKillResult(status="killed", command="sleep 30", exit_code=-9))
    await runtime.kill_background_task("shell", TASK_ID)

    runtime.begin_plan_turn("plan something")

    assert is_plan_active(runtime.run.state)
    # Planning receives user-kill notices through the same delivery paths as
    # ordinary turns, so waiting work can account for the stopped task.
    assert any("killed by the user" in text for text in _reminder_texts(runtime))
    assert runtime.notices.user_kills == {}


@pytest.mark.asyncio
async def test_run_switch_during_a_shell_kill_drops_the_notice(tmp_path, monkeypatch):
    # The kill's await windows (grace + persist IO) can interleave with
    # clear/load/rollback. _reset_turn_notices already dropped the old run's
    # mailbox BEFORE the stash runs, so the stash must not resurrect the
    # notice into a timeline that never saw the task; the residual log still
    # lands under the run that owned it.
    runtime = _runtime(tmp_path)
    old_run_id = runtime.run.id

    def switching_kill(task_id: str, *, caller_run_id: str) -> UserKillResult:
        assert caller_run_id == old_run_id  # ownership was settled pre-await
        runtime.clear_history()  # the run switch lands mid-kill
        return UserKillResult(status="killed", command="sleep 30", exit_code=-9, log_text="tail")

    monkeypatch.setattr(shell_background, "kill_task_for_user", switching_kill)

    outcome = await runtime.kill_background_task("shell", TASK_ID)

    assert outcome.status == "ok"  # the process WAS killed
    # …but nothing was stashed, so no kill bubble can ever be rendered: the
    # frontend must not read "ok" as "the user will hear about it elsewhere".
    assert outcome.notice_stashed is False
    assert runtime.notices.user_kills == {}
    old_files = list(runtime.tool_output_store.output_dir(old_run_id).glob("bash-killed-*"))
    assert len(old_files) == 1
    new_dir = runtime.tool_output_store.output_dir(runtime.run.id)
    assert not new_dir.exists() or not list(new_dir.glob("bash-killed-*"))


@pytest.mark.asyncio
async def test_run_switch_during_a_subagent_kill_drops_the_notice(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    task_id = _spawn_running_subagent(runtime)
    await asyncio.sleep(0)
    registry = runtime.subagent_registry
    real_kill = registry.kill

    async def switching_kill(kill_task_id: str, *, caller_run_id: str):
        result = await real_kill(kill_task_id, caller_run_id=caller_run_id)
        runtime.clear_history()  # the run switch lands between settle and stash
        return result

    monkeypatch.setattr(registry, "kill", switching_kill)

    outcome = await runtime.kill_background_task("subagent", task_id)

    assert outcome.status == "ok"
    assert outcome.notice_stashed is False
    assert runtime.notices.user_kills == {}
    runtime.begin_turn("hello")
    assert all("killed by the user" not in text for text in _reminder_texts(runtime))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "replacement",
    ["rollback_before", "rollback_after", "rollback_twice", "load_before", "load_after", "load_other", "clear"],
)
@pytest.mark.parametrize("settled_before_reset", [False, True])
@pytest.mark.parametrize("auto_wake", [False, True])
async def test_subagent_kill_crossing_run_replacement_requires_surviving_spawn(
    tmp_path, monkeypatch, replacement, settled_before_reset, auto_wake
):
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    other_run_id = runtime.save_run().run_id
    runtime.clear_history()
    runtime.begin_turn("start")
    checkpoint = runtime.create_run_checkpoint(kind="manual_save")
    before_spawn = checkpoint
    started, cancelling, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    kill_settled, return_kill = asyncio.Event(), asyncio.Event()

    async def executor(request, *, on_event=None):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelling.set()
            await release.wait()
            raise

    registry = SubagentTaskRegistry(executor=executor, output_store=runtime.subagent_output_store, max_concurrent=4)
    runtime.resources.subagent_registry = registry
    task_id = registry.spawn(
        SubagentRequest(task="map", expected_output="anchors"),
        owner_run_id=runtime.run.id,
        task_brief="map",
    )
    _append_spawn_result(runtime, task_id)
    if replacement.endswith("after") or replacement == "rollback_twice":
        checkpoint = runtime.create_run_checkpoint(kind="manual_save")
    await asyncio.wait_for(started.wait(), 2)
    if settled_before_reset:
        real_kill = registry.kill

        async def held_result(*args, **kwargs):
            result = await real_kill(*args, **kwargs)
            kill_settled.set()
            await return_kill.wait()
            return result

        monkeypatch.setattr(registry, "kill", held_result)
        release.set()
    session = AgentSession(runtime, background_wake=auto_wake)
    pending = asyncio.create_task(session.kill_background_task("subagent", task_id))
    try:
        await asyncio.wait_for((kill_settled if settled_before_reset else cancelling).wait(), 2)
        assert not pending.done()
        if replacement.startswith("rollback"):
            result = session.rollback(checkpoint.checkpoint_id, restore_workspace=False)
            if replacement == "rollback_twice":
                result = session.rollback(before_spawn.checkpoint_id, restore_workspace=False)
        elif replacement.startswith("load"):
            result = await session.load_run(other_run_id if replacement == "load_other" else runtime.run.id)
        else:
            result = session.clear_conversation()
        assert result.status in {"ok", "noop"}
        assert runtime.notices.user_kills == {}
    finally:
        release.set()
        return_kill.set()
        outcome = await asyncio.wait_for(pending, 2)
    survives = replacement.endswith("after")
    assert outcome.status == "ok"
    assert outcome.message
    assert bool(runtime.notices.user_kills) is survives
    assert outcome.notice_expected is (survives and auto_wake)
    assert session.has_pending_background_wake() is (survives and auto_wake)
    if survives and auto_wake:
        assert runtime.begin_wake_turn() is runtime.run
    else:
        runtime.begin_turn("after replacement")
    reminders = "\n".join(_reminder_texts(runtime))
    assert (f"[killed subagent task '{task_id}']" in reminders) is survives
    assert f"subagent task '{task_id}' was lost" not in reminders
    assert len(_killed_events(runtime.run)) == int(survives)
    assert not session.has_pending_background_wake()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "retained_spawn",
    ["valid", "windows", "removed", "other_invocation", "missing_identity", "foreign_tool", "foreground", "failed"],
)
@pytest.mark.parametrize("await_phase", ["kill", "persist"])
async def test_shell_kill_crossing_rollback_checks_spawn_invocation(tmp_path, monkeypatch, retained_spawn, await_phase):
    import threading

    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    runtime.begin_turn("start")
    checkpoint = runtime.create_run_checkpoint(kind="manual_save")
    tool_name = {"windows": "shell", "foreign_tool": "read_file"}.get(retained_spawn, "bash")
    runtime.history.append_tool_observation(
        ToolObservation(
            tool_call_id="spawn",
            tool_name=tool_name,
            arguments={"run_in_background": retained_spawn != "foreground"},
            invocation_id="another-spawn" if retained_spawn == "other_invocation" else "spawn-invocation",
            result=ToolResult(status="error" if retained_spawn == "failed" else "ok", text="background task started"),
        )
    )
    if retained_spawn != "removed":
        checkpoint = runtime.create_run_checkpoint(kind="manual_save")
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()

    def pause():
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)

    def kill(task_id, *, caller_run_id):
        if await_phase == "kill":
            pause()
        return UserKillResult(
            status="killed",
            command="sleep 30",
            exit_code=-9,
            log_text="tail",
            explanation="",
            spawn_invocation_id="" if retained_spawn == "missing_identity" else "spawn-invocation",
        )

    persist = runtime.background._persist_residual_output

    def held_persist(*args):
        if await_phase == "persist":
            pause()
        return persist(*args)

    monkeypatch.setattr(shell_background, "kill_task_for_user", kill)
    monkeypatch.setattr(runtime.background, "_persist_residual_output", held_persist)
    old_run = runtime.run
    pending = asyncio.create_task(runtime.kill_background_task("shell", TASK_ID))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert runtime.rollback(checkpoint.checkpoint_id, restore_workspace=False).applied
        assert runtime.run is not old_run and runtime.run.id == old_run.id
    finally:
        release.set()
        outcome = await asyncio.wait_for(pending, 2)
    assert outcome.status == "ok"
    surviving_spawn = retained_spawn in {"valid", "windows"}
    assert outcome.notice_stashed is surviving_spawn
    assert bool(runtime.notices.user_kills) is surviving_spawn
    assert list(runtime.tool_output_store.output_dir(old_run.id).glob("bash-killed-*"))
    runtime.begin_turn("after rollback")
    reminders = "\n".join(_reminder_texts(runtime))
    assert (f"background bash task '{TASK_ID}'" in reminders) is surviving_spawn


@pytest.mark.asyncio
async def test_run_switch_drops_stashed_kill_notices(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _install_shell_kill(monkeypatch, UserKillResult(status="killed", command="sleep 30", exit_code=-9))
    await runtime.kill_background_task("shell", TASK_ID)
    assert runtime.notices.user_kills

    runtime.clear_history()

    assert runtime.notices.user_kills == {}
    runtime.begin_turn("hello")
    assert all("killed by the user" not in text for text in _reminder_texts(runtime))


@pytest.mark.asyncio
async def test_kill_notice_alone_opens_a_wake_turn(tmp_path, monkeypatch):
    # A successful kill rings the wake doorbell: the agent may be idle-waiting
    # on the (now suppressed) completion, so the stashed notice must open a
    # wake turn by itself instead of deadlocking until the next user message.
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    _install_shell_kill(monkeypatch, UserKillResult(status="killed", command="sleep 30", exit_code=-9))
    await runtime.kill_background_task("shell", TASK_ID)

    run = runtime.begin_wake_turn()

    assert run is runtime.run
    assert any("killed by the user" in text for text in _reminder_texts(runtime))
    assert runtime.notices.user_kills == {}
    assert _killed_events(runtime.run)
    # Drained: a stale doorbell never opens an empty turn.
    assert runtime.begin_wake_turn() is None


@pytest.mark.asyncio
async def test_wake_checkpoint_failure_keeps_the_kill_notice(tmp_path, monkeypatch):
    # The mailbox is a notice source peeked and marked only after the wake
    # checkpoint — a checkpoint failure must not consume the notice.
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    _install_shell_kill(monkeypatch, UserKillResult(status="killed", command="sleep 30", exit_code=-9))
    await runtime.kill_background_task("shell", TASK_ID)

    def broken_checkpoint(**kwargs):
        raise RuntimeError("store down")

    runtime.persistence.create_run_checkpoint = broken_checkpoint
    with pytest.raises(RuntimeError, match="store down"):
        runtime.begin_wake_turn()

    assert runtime.notices.user_kills
    del runtime.persistence.create_run_checkpoint
    runtime.begin_turn("hello")
    assert runtime.notices.user_kills == {}


@pytest.mark.asyncio
async def test_wake_turn_carries_the_kill_notice_along(tmp_path, monkeypatch):
    # A wake opened by another task's completion delivers the kill mailbox in
    # the same turn — one wake, both stories, in the begin_turn layout: one
    # carried message, completion before kill.
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [_task_exit()])
    _install_shell_kill(monkeypatch, UserKillResult(status="killed", command="sleep 30", exit_code=-9))
    await runtime.kill_background_task("shell", TASK_ID)

    run = runtime.begin_wake_turn()

    assert run is runtime.run
    appended = "\n".join(_reminder_texts(runtime))
    assert "task 'abc123'" in appended  # the completion that woke the session
    assert "killed by the user" in appended
    assert runtime.notices.user_kills == {}
    [carried] = [
        llm_text(item.content)
        for item in runtime.history.items()
        if item.metadata.runtime_reminder and not item.metadata.runtime_reminder_no_carry
    ]
    assert carried.index("task 'abc123'") < carried.index("killed by the user")
    kinds = [event.kind for event in runtime.run.events]
    assert kinds.index(EventKind.BACKGROUND_TASK_NOTIFIED) < kinds.index(EventKind.BACKGROUND_TASK_KILLED)
