from __future__ import annotations

from austere.app.replay import ReplayView
from austere.app.session import SessionStatus
from austere.app.views import TaskPanelRow
from austere.core.runtime.event import EventKind
from austere.tui.adapter import TerminalAdapter
from austere.tui.transcript.viewport import TranscriptViewport
from tests.helpers.tui_events import _event


def _status(tasks=()):
    return SessionStatus("react-v2", "model", "default", False, 0, 100_000, 0, tasks)


def _text(store):
    viewport = TranscriptViewport(store)
    return "\n".join("".join(text for _style, text in row) for row in viewport.visible(80, 200))


def test_turn_status_and_todo_scroll_with_history_and_finish_in_place(recording_console):
    frontend = TerminalAdapter()
    store = recording_console.transcript = frontend.presentation.store
    frontend.apply_status(_status((TaskPanelRow("1", "pending", "latest todo"),)))
    task_id = store.blocks[-1].id
    frontend._begin_turn()
    frontend.reset_run_events()
    status_id = store.blocks[-2].id
    recording_console.print("message after starting")
    assert store.blocks[-2].id == status_id
    assert store.blocks[-1].id == task_id
    assert "stop" in _text(store)
    assert frontend._exec_region() == []
    frontend._end_turn()
    assert store.blocks[-2].id == status_id
    assert store.blocks[-1].id == task_id
    assert "stop" not in _text(store)
    first_finished = store.blocks[-2]
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend._end_turn()
    assert store.blocks[store.positions[status_id]] is first_finished
    assert store.blocks[-1].id == task_id


def test_task_updates_replace_one_tail_and_empty_roster_removes_it(recording_console):
    frontend = TerminalAdapter()
    store = recording_console.transcript = frontend.presentation.store
    for status in ("pending", "in_progress", "completed"):
        frontend.on_event(
            _event(
                EventKind.TOOL_CALL_COMPLETED,
                name="task_update",
                status="ok",
                provider_metadata={"tasks": [{"id": "1", "subject": "job", "status": status}]},
            )
        )
        assert len(store.blocks) == 1
        assert store.blocks[0].id == 0
    assert "job" in _text(store)
    revision = store.revision
    frontend.apply_status(_status((TaskPanelRow("1", "completed", "job"),)))
    assert store.revision == revision
    frontend.apply_status(_status())
    assert not store.blocks


def test_replacing_history_refreshes_tasks_from_current_session(recording_console):
    frontend = TerminalAdapter()
    store = recording_console.transcript = frontend.presentation.store

    class Session:
        tasks = (TaskPanelRow("old", "pending", "old job"),)

        def status(self):
            return _status(self.tasks)

    session = Session()
    frontend.bind_session(session)
    store.append(("old message",), {})
    session.tasks = (TaskPanelRow("new", "pending", "restored job"),)
    frontend.replace_transcript(ReplayView(entries=()))
    assert "old job" not in _text(store)
    assert "restored job" in _text(store)
    assert "old message" not in _text(store)
    session.tasks = ()
    frontend.replace_transcript(None)
    assert not store.blocks


def test_unread_and_scrolling_do_not_pin_tasks_to_the_screen(recording_console):
    frontend = TerminalAdapter()
    store = recording_console.transcript = frontend.presentation.store
    for index in range(100):
        store.append((f"message {index}",), {})
    frontend.apply_status(_status((TaskPanelRow("1", "pending", "todo tail"),)))
    viewport = TranscriptViewport(store)
    viewport.visible(80, 5)
    viewport.home()
    before = viewport.visible(80, 5)
    frontend.apply_status(_status((TaskPanelRow("1", "in_progress", "todo tail"),)))
    assert viewport.visible(80, 5) == before
    assert viewport.unread
    assert "todo tail" not in "".join(text for row in before for _, text in row)
