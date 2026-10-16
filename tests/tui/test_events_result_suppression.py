from __future__ import annotations

import pytest

from austere.core.runtime.event import EventKind
from austere.tui.stream import on_event_v2, reset_event_stream_v2, suppress_next_write_result_detail
from austere.tui.transcript.model import TranscriptStore
from tests.helpers.tui_events import _event

# update_file result text is diff-less now; the diff rides the completed event
# as result.display_diff, which is what the renderer shows on the unsuppressed
# (auto-approved / replay) path.
_UPDATE_SUMMARY = "Successfully updated x.py: 3 -> 3 chars"
_UPDATE_DIFF = "--- x.py (before)\n+++ x.py (after)\n@@ -1 +1 @@\n-old\n+new"


def test_tool_call_completed_renders_run_bash_output(recording_console):
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="run_bash",
            arguments={"command": "echo hi"},
            status="ok",
            text="hi\n[exit code: 0]",
        )
    )
    out = recording_console.export_text()
    assert "exit 0" in out
    assert "hi" in out


def test_tool_call_completed_renders_write_file_path(recording_console):
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="write_file",
            arguments={"file_path": "x.py"},
            status="ok",
            text="wrote file",
        )
    )
    out = recording_console.export_text()
    assert "Write" in out
    assert "x.py" in out
    assert "?" not in out


def test_write_file_completed_suppresses_content_after_approval(recording_console):
    arguments = {"file_path": "x.py", "content": "secret line 1\nsecret line 2\n"}
    suppress_next_write_result_detail("write_file", arguments)

    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="write_file",
            arguments=arguments,
            status="ok",
            text="wrote file",
        )
    )

    out = recording_console.export_text()
    assert "Write" in out
    assert "x.py" in out
    assert "secret line" not in out


@pytest.mark.parametrize("name", ["write_file", "update_file"])
def test_suppressed_file_result_without_call_has_success_bullet(recording_console, name):
    store = recording_console.transcript = TranscriptStore()
    arguments = {"file_path": "x.py", "content": "new", "old_string": "old", "new_string": "new"}
    suppress_next_write_result_detail(name, arguments)
    on_event_v2(_event(EventKind.TOOL_CALL_COMPLETED, name=name, arguments=arguments, status="ok", text="wrote"))
    assert len(store.blocks) == 1
    margin = store.blocks[0].objects[0]
    assert margin.marker == "●"
    assert margin.marker_style == "success"


def test_write_file_completed_without_approval_caps_content(recording_console):
    arguments = {"file_path": "x.py", "content": "\n".join(f"row {i}" for i in range(60))}

    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="write_file",
            arguments=arguments,
            status="ok",
            text="wrote file",
        )
    )

    out = recording_console.export_text()
    assert "row 0" in out
    assert "row 9" in out
    assert "row 10" not in out
    assert "50 more lines" in out


def test_exit_plan_mode_completed_suppresses_plan_after_approval(recording_console):
    # The plan review panel already displayed the plan; the approved
    # completion collapses to a line, without a "?" placeholder for the
    # file_path argument this tool does not have.
    suppress_next_write_result_detail("exit_plan_mode", {})

    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="exit_plan_mode",
            arguments={},
            status="ok",
            text="The approved plan is saved at austere://plans/plan-fix.md",
            display_metadata={"plan_document": "# Plan\n1. Read config\n2. Call API\n"},
        )
    )

    out = recording_console.export_text()
    assert "ExitPlanMode" in out
    assert "Read config" not in out
    assert "?" not in out


def test_exit_plan_mode_completed_without_approval_renders_plan(recording_console):
    # Auto approval never opens a review panel, so the completion is the
    # user's only view of the approved plan.
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="exit_plan_mode",
            arguments={},
            status="ok",
            text="The approved plan is saved at austere://plans/plan-fix.md",
            display_metadata={"plan_document": "# Plan\n1. Read config\n2. Call API\n"},
        )
    )

    out = recording_console.export_text()
    assert "plan approved" in out
    assert "austere://plans/plan-fix.md" in out
    assert "Read config" in out
    assert "Call API" in out


def test_update_file_completed_suppresses_diff_after_approval_preview(recording_console):
    arguments = {"file_path": "x.py", "old_string": "old", "new_string": "new"}
    suppress_next_write_result_detail("update_file", arguments)

    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="update_file",
            arguments=arguments,
            status="ok",
            text=_UPDATE_SUMMARY,
            display_diff=_UPDATE_DIFF,
        )
    )

    out = recording_console.export_text()
    assert "Update" in out
    assert "x.py" in out
    assert "- old" not in out
    assert "+ new" not in out


def test_update_file_completed_suppression_is_consumed_once(recording_console):
    arguments = {"file_path": "x.py", "old_string": "old", "new_string": "new"}
    suppress_next_write_result_detail("update_file", arguments)

    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="update_file",
            arguments=arguments,
            status="ok",
            text=_UPDATE_SUMMARY,
            display_diff=_UPDATE_DIFF,
        )
    )
    recording_console.export_text(clear=True)
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="update_file",
            arguments=arguments,
            status="ok",
            text=_UPDATE_SUMMARY,
            display_diff=_UPDATE_DIFF,
        )
    )

    out = recording_console.export_text()
    assert "- old" in out
    assert "+ new" in out


def test_update_file_completed_suppression_resets_for_replay(recording_console):
    arguments = {"file_path": "x.py", "old_string": "old", "new_string": "new"}
    suppress_next_write_result_detail("update_file", arguments)
    reset_event_stream_v2()

    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="update_file",
            arguments=arguments,
            status="ok",
            text=_UPDATE_SUMMARY,
            display_diff=_UPDATE_DIFF,
        )
    )

    out = recording_console.export_text()
    assert "- old" in out
    assert "+ new" in out


def test_update_file_completed_error_ignores_suppression(recording_console):
    arguments = {"file_path": "x.py", "old_string": "old", "new_string": "new"}
    suppress_next_write_result_detail("update_file", arguments)

    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="update_file",
            arguments=arguments,
            status="error",
            text="Error writing file: denied",
        )
    )

    out = recording_console.export_text()
    assert "Error writing file: denied" in out


def test_update_file_completed_error_consumes_suppression(recording_console):
    arguments = {"file_path": "x.py", "old_string": "old", "new_string": "new"}
    suppress_next_write_result_detail("update_file", arguments)

    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="update_file",
            arguments=arguments,
            status="error",
            text="Error writing file: denied",
        )
    )
    recording_console.export_text(clear=True)
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name="update_file",
            arguments=arguments,
            status="ok",
            text=_UPDATE_SUMMARY,
            display_diff=_UPDATE_DIFF,
        )
    )

    out = recording_console.export_text()
    assert "- old" in out
    assert "+ new" in out
