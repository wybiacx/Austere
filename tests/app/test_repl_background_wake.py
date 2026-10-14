from __future__ import annotations

import asyncio

import pytest

from austere.app import repl as repl_module
from austere.app.attachments import (
    PromptSubmission,
)
from austere.app.session import AgentSession
from austere.core.llm import SingleModelRouter
from austere.core.runtime.event import EventKind
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.implementations.shell import background as shell_background
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.repl_commands import (
    CaptureMessagesLLM,
    RecordingReplUI,
    SubmissionReplUI,
    _message_texts,
    _runtime,
)


class _FakeBackgroundExits:
    def __init__(self, entries):
        self.entries = list(entries)
        self.marked: list[str] = []
        self.listeners: list[object] = []

    def pending(self, run_id: str):
        return tuple(entry for entry in self.entries if entry.task_id not in self.marked)

    def mark(self, task_ids):
        self.marked.extend(task_ids)


def _install_background_exits(monkeypatch, entries) -> _FakeBackgroundExits:
    fake = _FakeBackgroundExits(entries)
    monkeypatch.setattr(shell_background, "pending_exit_notifications", fake.pending)
    monkeypatch.setattr(shell_background, "mark_exit_notified", fake.mark)
    # Keep repl_v2's enable_background_wake from installing a real global
    # listener that would outlive the test.
    monkeypatch.setattr(shell_background, "set_task_exit_listener", fake.listeners.append)
    return fake


def _bg_task_exit(task_id: str = "abc123") -> shell_background.BackgroundTaskExit:
    return shell_background.BackgroundTaskExit(
        task_id=task_id, command="sleep 5", pid=4242, exit_code=0, explanation="let the fixture settle"
    )


class WakeCapableReplUI(RecordingReplUI):
    """Blocks the prompt until the wake turn ends, then submits /exit."""

    supports_background_wake = True

    def __init__(self):
        super().__init__()
        self.wake_begins = 0
        self.wake_ends = 0
        self.release_exit = asyncio.Event()

    async def read_submission(self, *, allow_rollback_shortcut: bool = False) -> PromptSubmission:
        await self.release_exit.wait()
        return PromptSubmission(text="/exit")

    def begin_wake_turn_display(self) -> None:
        self.wake_begins += 1

    def end_wake_turn_display(self) -> None:
        self.wake_ends += 1
        self.release_exit.set()


class WakeCapableSubmissionReplUI(SubmissionReplUI):
    supports_background_wake = True

    def __init__(self, submissions):
        super().__init__(submissions)
        self.wake_begins = 0

    def begin_wake_turn_display(self) -> None:
        self.wake_begins += 1

    def end_wake_turn_display(self) -> None:
        return None


@pytest.mark.asyncio
@pytest.mark.parametrize("user_submission", [False, True])
async def test_repl_reminder_wake_respects_user_submission(tmp_path, monkeypatch, user_submission):
    from austere.core.tools.implementations.reminder import ReminderRegistry
    from tests.helpers.reminders import ReminderClock

    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])
    clock = ReminderClock()
    registry = ReminderRegistry(lambda: runtime.run.state.data, clock=clock.time, call_later=clock.call_later)
    runtime.resources.reminder_registry = registry
    registry.create("check deployment", 1)
    clock.advance(1)
    runtime.models.router = SingleModelRouter(CaptureMessagesLLM())
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())
    frontend = WakeCapableSubmissionReplUI([PromptSubmission(text="/exit")]) if user_submission else WakeCapableReplUI()
    try:
        await asyncio.wait_for(repl_module.repl_v2(AgentSession(runtime, background_wake=True), frontend), timeout=10)
        assert frontend.wake_begins == (0 if user_submission else 1)
        notices = [event for event in runtime.run.events if event.kind == EventKind.REMINDER_DUE]
        assert len(notices) == (0 if user_submission else 1)
        assert bool(registry.peek_due()) == user_submission
    finally:
        registry.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("planning", [False, True])
async def test_repl_wake_turn_runs_when_background_task_finishes(tmp_path, monkeypatch, planning):
    runtime = _runtime(tmp_path)
    if planning:
        runtime.begin_plan_turn("inspect the pending work")
    runtime.models.router = SingleModelRouter(CaptureMessagesLLM())
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())
    fake = _install_background_exits(monkeypatch, [_bg_task_exit()])
    session = AgentSession(runtime, background_wake=True)
    frontend = WakeCapableReplUI()

    await asyncio.wait_for(repl_module.repl_v2(session, frontend), timeout=10)

    assert frontend.wake_begins == 1
    assert frontend.wake_ends == 1
    assert fake.marked == ["abc123"]
    # The wake bubble travels as a durable event now (rendered by the TUI
    # handler), emitted after the notification landed in history.
    notified = [event for event in runtime.run.events if event.kind is EventKind.BACKGROUND_TASK_NOTIFIED]
    assert [event.payload for event in notified] == [
        {
            "tasks": [
                {
                    "task_id": "abc123",
                    "command": "sleep 5",
                    "explanation": "let the fixture settle",
                    "exit_code": 0,
                }
            ]
        }
    ]
    # The wake turn opened with the completion reminder and ran the graph.
    assert any("task 'abc123'" in text for text in _message_texts(runtime.history))


@pytest.mark.asyncio
async def test_repl_wake_turn_error_prints_and_keeps_repl_alive(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [_bg_task_exit()])
    session = AgentSession(runtime, background_wake=True)
    frontend = WakeCapableReplUI()

    async def _overloaded_wake():
        raise RuntimeError("Our servers are currently overloaded. Please try again later.")

    monkeypatch.setattr(session, "submit_background_wake", _overloaded_wake)

    await asyncio.wait_for(repl_module.repl_v2(session, frontend), timeout=10)

    # The wake turn failed, but the loop survived to read /exit: the error was
    # printed instead of escaping repl_v2 and killing the process.
    assert frontend.wake_begins == 1
    assert frontend.wake_ends == 1
    assert any("overloaded" in message for message in frontend.error_messages)


@pytest.mark.asyncio
async def test_repl_submission_outranks_pending_wake(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [_bg_task_exit()])
    session = AgentSession(runtime, background_wake=True)
    frontend = WakeCapableSubmissionReplUI([])  # immediately submits /exit

    await asyncio.wait_for(repl_module.repl_v2(session, frontend), timeout=10)

    # Both race branches were ready; the submission won and no wake turn ran.
    assert frontend.wake_begins == 0


class InterruptingWakeReplUI(RecordingReplUI):
    """Ctrl+C at the idle prompt while the wake race is armed."""

    supports_background_wake = True

    def begin_wake_turn_display(self) -> None:
        return None

    def end_wake_turn_display(self) -> None:
        return None

    async def read_submission(self, *, allow_rollback_shortcut: bool = False) -> PromptSubmission:
        raise KeyboardInterrupt


@pytest.mark.asyncio
async def test_repl_idle_interrupt_exits_through_the_wake_race(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _install_background_exits(monkeypatch, [])  # nothing pending: the doorbell never rings
    session = AgentSession(runtime, background_wake=True)
    frontend = InterruptingWakeReplUI()

    await asyncio.wait_for(repl_module.repl_v2(session, frontend), timeout=10)

    # The interrupt reached repl_v2's exit handler instead of escaping the
    # prompt task and taking the event loop down with it.
    assert frontend.info_messages[0] == "Goodbye. You can resume this run with:"


@pytest.mark.asyncio
async def test_repl_without_wake_capability_never_races(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    fake = _install_background_exits(monkeypatch, [_bg_task_exit()])
    session = AgentSession(runtime, background_wake=True)
    frontend = SubmissionReplUI([])  # duck-typed fake without the wake surface

    await asyncio.wait_for(repl_module.repl_v2(session, frontend), timeout=10)

    # No wake turn ran: the pending exit was never drained.
    assert fake.marked == []
