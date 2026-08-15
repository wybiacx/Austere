from __future__ import annotations

from austere.core.runtime.event import EventKind
from austere.core.tools.implementations.shell import background as shell_background
from austere.core.tools.implementations.shell.background import BackgroundTaskExit


class _FakeBackgroundExits:
    """Stand-in for the shell background registry's notification queries."""

    def __init__(self, entries):
        self.entries = list(entries)
        self.marked: list[str] = []

    def pending(self, run_id: str):
        return tuple(entry for entry in self.entries if entry.task_id not in self.marked)

    def mark(self, task_ids):
        self.marked.extend(task_ids)


def _install_background_exits(monkeypatch, entries) -> _FakeBackgroundExits:
    fake = _FakeBackgroundExits(entries)
    monkeypatch.setattr(shell_background, "pending_exit_notifications", fake.pending)
    monkeypatch.setattr(shell_background, "mark_exit_notified", fake.mark)
    return fake


def _task_exit(
    task_id: str = "abc123",
    command: str = "sleep 5",
    explanation: str = "let the fixture settle",
) -> BackgroundTaskExit:
    return BackgroundTaskExit(task_id=task_id, command=command, pid=4242, exit_code=0, explanation=explanation)


def _notified_events(run):
    return [event for event in run.events if event.kind is EventKind.BACKGROUND_TASK_NOTIFIED]
