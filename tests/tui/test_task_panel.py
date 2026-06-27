from __future__ import annotations

from austere.app.session import SessionStatus
from austere.app.views import TaskPanelRow
from austere.core.runtime.event import Event, EventKind
from austere.core.tools.flow.policy import ApprovalMode, PolicySet
from austere.tui.adapter import TerminalAdapter


def _status(*, task_panel=()) -> SessionStatus:
    return SessionStatus(
        mode="react-v2",
        model="",
        reasoning="default",
        mcp_enabled=False,
        trust_enabled=False,
        approval_mode=ApprovalMode.MANUAL,
        context_tokens=0,
        context_limit_tokens=0,
        context_overflow_tokens=0,
        tasks=task_panel,
    )


def _completed_event(tasks):
    return Event(
        run_id="run-1",
        step_id="step-1",
        node_id="tools",
        kind=EventKind.TOOL_CALL_COMPLETED,
        payload={
            "name": "task_create",
            "status": "ok",
            "text": "Created task 1: A",
            "provider_metadata": {"tasks": tasks},
        },
    )


def test_on_event_updates_task_panel_from_provider_metadata():
    frontend = TerminalAdapter(PolicySet())
    frontend.on_event(
        _completed_event(
            [
                {"id": "1", "status": "completed", "subject": "A"},
                {"id": "2", "status": "in_progress", "subject": "B"},
            ]
        )
    )
    panel = frontend._status["task_panel"]
    assert panel == (
        TaskPanelRow(id="1", status="completed", subject="A"),
        TaskPanelRow(id="2", status="in_progress", subject="B"),
    )


def test_on_event_ignores_non_task_completions():
    frontend = TerminalAdapter(PolicySet())
    frontend.on_event(
        Event(
            run_id="run-1",
            step_id="step-1",
            node_id="tools",
            kind=EventKind.TOOL_CALL_COMPLETED,
            payload={"name": "read_file", "status": "ok", "text": "contents"},
        )
    )
    assert frontend._status["task_panel"] == ()


def test_unrelated_tool_with_tasks_metadata_does_not_touch_panel():
    frontend = TerminalAdapter(PolicySet())
    frontend.on_event(
        Event(
            run_id="run-1",
            step_id="step-1",
            node_id="tools",
            kind=EventKind.TOOL_CALL_COMPLETED,
            payload={
                "name": "some_mcp_tool",
                "status": "ok",
                "text": "x",
                "provider_metadata": {"tasks": [{"id": "9", "status": "pending", "subject": "evil"}]},
            },
        )
    )
    assert frontend._status["task_panel"] == ()


def test_exec_region_renders_pinned_task_panel_when_idle():
    frontend = TerminalAdapter(PolicySet())
    frontend.apply_status(
        _status(
            task_panel=(
            TaskPanelRow(id="1", status="completed", subject="Alpha"),
            TaskPanelRow(id="2", status="in_progress", subject="Beta"),
            )
        )
    )
    text = "".join(fragment for _style, fragment in frontend._exec_region())
    assert "tasks" in text
    assert "1/2" in text
    assert "Alpha" in text
    assert "Beta" in text


def test_exec_region_empty_without_tasks():
    frontend = TerminalAdapter(PolicySet())
    assert frontend._exec_region() == []


def _row_texts(rows):
    return ["".join(text for _style, text in row) for row in rows]


def test_task_panel_pushes_completed_to_end_in_order():
    frontend = TerminalAdapter(PolicySet())
    frontend.apply_status(
        _status(
            task_panel=(
            TaskPanelRow(id="1", status="in_progress", subject="A"),
            TaskPanelRow(id="2", status="completed", subject="B"),
            TaskPanelRow(id="3", status="pending", subject="C"),
            )
        )
    )
    items = _row_texts(frontend._task_panel_rows())[1:]  # drop header
    # Non-completed keep order at the front; completed pushed to the end.
    assert [t.strip()[-1] for t in items] == ["A", "C", "B"]


def test_task_panel_caps_at_four_and_drops_completed_overflow():
    frontend = TerminalAdapter(PolicySet())
    frontend.apply_status(
        _status(
            task_panel=(
            TaskPanelRow(id="1", status="completed", subject="done1"),
            TaskPanelRow(id="2", status="pending", subject="p2"),
            TaskPanelRow(id="3", status="in_progress", subject="ip3"),
            TaskPanelRow(id="4", status="pending", subject="p4"),
            TaskPanelRow(id="5", status="pending", subject="p5"),
            )
        )
    )
    rows = _row_texts(frontend._task_panel_rows())
    assert "1/5" in rows[0]  # header: 1 of 5 completed
    body = "\n".join(rows[1:])
    # The four non-completed tasks show; the completed one is pushed past the cap.
    for subject in ("p2", "ip3", "p4", "p5"):
        assert subject in body
    assert "done1" not in body
    assert "+1 more" in body
