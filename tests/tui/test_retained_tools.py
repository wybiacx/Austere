from __future__ import annotations

import pytest
from rich.cells import cell_len

from austere.core.runtime.event import EventKind
from austere.tui.blocks.clamp import COMMAND_MAX_WIDTH
from austere.tui.stream import flush_event_stream_v2, on_event_v2
from austere.tui.stream.retained import refresh_retained_tools
from austere.tui.stream.state import get_event_stream_state
from austere.tui.theme import PALETTE
from austere.tui.transcript.copy_map import render_copy_layout
from austere.tui.transcript.model import TranscriptStore
from austere.tui.transcript.render import render_block
from tests.helpers.tui_events import _event


def _text(store):
    return "\n".join(
        "".join(text for _style, text in row)
        for block in store.blocks
        for row in render_block(block.for_display(store.expanded), 100)
    )


def _call(kind, name, args, identity="call-1", **payload):
    on_event_v2(_event(kind, node_id="tools", name=name, arguments=args, invocation_id=identity, **payload))


@pytest.mark.parametrize("name", ["bash", "shell", "run_bash"])
def test_execution_updates_and_finishes_the_same_block(recording_console, name):
    store = recording_console.transcript = TranscriptStore()
    tasks = store.set_tail("tasks", ("todo",), {})
    args = {"command": "printf hello", "explanation": "verify"}
    _call(EventKind.TOOL_CALL_STARTED, name, args)
    _call(EventKind.POLICY_DECIDED, name, args, decision="allow")
    record = next(iter(get_event_stream_state().retained_tools.values()))
    identity = record.block_id
    assert store.blocks[-1].id == tasks
    assert "printf hello" in _text(store)
    _call(EventKind.TOOL_OUTPUT_DELTA, name, args, stream="stdout", text="partial\n")
    assert "partial" in _text(store)
    content_revision = store.content_revision
    refresh_retained_tools()
    assert store.content_revision == content_revision
    recording_console.print("independent notice")
    _call(EventKind.TOOL_CALL_COMPLETED, name, args, status="ok", text="hello\n[exit code: 0]", duration_ms=123)
    assert identity in store.positions
    assert not get_event_stream_state().retained_tools
    text = _text(store)
    assert "partial" not in text
    assert text.count("printf hello") == 1
    assert text.index("hello") < text.index("independent notice") < text.index("todo")


@pytest.mark.parametrize("name", ["bash", "shell", "run_bash"])
@pytest.mark.parametrize("expanded", [False, True])
@pytest.mark.parametrize("width", [80, 200])
def test_running_execution_output_wraps_at_command_width(recording_console, name, expanded, width):
    store = recording_console.transcript = TranscriptStore()
    explanation = "H" * 130
    args = {"command": "printf test", "explanation": explanation}
    content = "BEGIN" + "中文" * 160 + "END"
    _call(EventKind.TOOL_CALL_STARTED, name, args)
    _call(EventKind.POLICY_DECIDED, name, args, decision="allow")
    _call(EventKind.TOOL_OUTPUT_DELTA, name, args, stream="stdout", text=content + "\n")
    block = store.blocks[0].for_display(expanded)
    rows = render_block(block, width)
    text_rows = ["".join(text for _, text in row) for row in rows]
    start = next(index for index, row in enumerate(text_rows) if "⎿" in row)
    assert all(cell_len(row[6:]) <= min(COMMAND_MAX_WIDTH, width - 8) for row in text_rows[start:])
    assert "END" in "".join(row[6:] for row in text_rows[start:])
    if width == 200:
        assert explanation in text_rows[0]
    if expanded:
        copied = render_copy_layout(block, width)
        assert copied.extract((start, 0), (len(rows) - 1, 1000)) == content
    else:
        assert len(text_rows[start:]) <= 7  # Six live rows and an optional notice.


def test_sync_exploration_keeps_action_grammar_and_count(recording_console):
    store = recording_console.transcript = TranscriptStore()
    args = {"task": "inspect code", "task_summary": "inspect code", "run_in_background": False}
    _call(EventKind.TOOL_CALL_STARTED, "explore", args)
    _call(EventKind.POLICY_DECIDED, "explore", args, decision="allow")
    identity = next(iter(get_event_stream_state().retained_tools))
    trail = '→ read_file({"file_path": "src/a.py"})\n→ read_file({"file_path": "src/b.py"})\n'
    _call(EventKind.TOOL_OUTPUT_DELTA, "explore", args, stream="stdout", text=trail)
    text = _text(store)
    assert "2 tools" in text
    assert "Reading" in text and "file_path" not in text
    _call(
        EventKind.TOOL_CALL_COMPLETED,
        "explore",
        args,
        status="ok",
        text="private answer",
        display_metadata={"subagent": {"tool_calls": 2, "duration_ms": 1000}},
    )
    assert identity in store.positions
    assert "private answer" not in _text(store)
    assert not get_event_stream_state().retained_tools


def test_repeated_identical_calls_do_not_reuse_history(recording_console):
    store = recording_console.transcript = TranscriptStore()
    args = {"command": "same"}
    ids = []
    for key in ("first", "second"):
        _call(EventKind.TOOL_CALL_STARTED, "bash", args, key)
        _call(EventKind.POLICY_DECIDED, "bash", args, key, decision="allow")
        ids.extend(get_event_stream_state().retained_tools)
        _call(EventKind.TOOL_CALL_COMPLETED, "bash", args, key, status="ok", text="[exit code: 0]")
    assert len(set(ids)) == 2
    assert all(identity in store.positions for identity in ids)


@pytest.mark.parametrize("width", [100, 24])
@pytest.mark.parametrize(
    "name,args",
    [
        ("read_file", {"file_path": "directory/long-file-name.py"}),
        ("grep", {"path": "directory", "pattern": "long-search-pattern"}),
        ("git_status", {"repo_path": "directory"}),
        ("skill", {"name": "long-skill-name"}),
        ("write_plan", {"name": "long-plan-name", "content": "draft"}),
        ("update_plan", {"name": "long-plan-name", "old_string": "draft", "new_string": "updated"}),
    ],
)
def test_read_batch_recent_operations_and_overflow_render_muted(recording_console, monkeypatch, name, args, width):
    monkeypatch.delenv("NO_COLOR", raising=False)
    store = recording_console.transcript = TranscriptStore()
    for index in range(3):
        _call(EventKind.TOOL_CALL_STARTED, name, args, str(index))
        _call(EventKind.TOOL_CALL_COMPLETED, name, args, str(index), status="ok", text="ok")

    rows = render_block(store.blocks[0], width)
    detail_start = next(index for index, row in enumerate(rows) if any("⎿" in text for _, text in row))
    details = rows[detail_start:]
    assert "+1 more" in "".join(text for row in details for _, text in row)
    # Inspect final terminal fragments, including wrapped/cropped text, rather
    # than just the style passed to ToolActivity before ClampedOutput renders.
    colors = [style for row in details for style, text in row if text.strip(" ⎿")]
    assert colors and all(style == PALETTE["muted"] for style in colors)
    head_colors = {style for row in rows[:detail_start] for style, text in row if text.strip(" ●")}
    assert len(head_colors) > 1  # The heading still has its shimmer gradient.


def test_read_batch_seals_in_place_and_retains_every_operation(recording_console):
    store = recording_console.transcript = TranscriptStore()
    for index in range(5):
        args = {"file_path": f"directory/file-{index}.py", "offset": index + 1}
        _call(EventKind.TOOL_CALL_STARTED, "read_file", args, str(index))
        if index == 0:
            identity = get_event_stream_state().read_batch_block_id
        assert get_event_stream_state().read_batch_block_id == identity
        _call(EventKind.TOOL_CALL_COMPLETED, "read_file", args, str(index), status="ok", text="not file content")
    flush_event_stream_v2()
    assert identity in store.positions
    assert "Read 5 files" in _text(store)
    assert "file-0.py" not in _text(store)
    store.set_expanded(True)
    assert all(f"file-{index}.py" in _text(store) for index in range(5))
    assert "not file content" not in _text(store)


@pytest.mark.parametrize("kind", [EventKind.TOOL_CALL_COMPLETED, EventKind.TOOL_DENIED])
def test_single_failed_read_keeps_its_block_identity(recording_console, kind):
    store = recording_console.transcript = TranscriptStore()
    args = {"file_path": "missing.py"}
    _call(EventKind.TOOL_CALL_STARTED, "read_file", args)
    identity = get_event_stream_state().read_batch_block_id
    _call(kind, "read_file", args, status="error", text="file not found")
    assert identity in store.positions
    assert get_event_stream_state().read_batch_block_id is None
    assert "file not found" in _text(store)
    store.set_expanded(True)
    assert "file not found" in _text(store)


@pytest.mark.parametrize("outcome", ["completed", "denied", "interrupted"])
def test_web_activity_converges_to_one_terminal_block(recording_console, outcome):
    store = recording_console.transcript = TranscriptStore()
    args = {"url": "https://example.com", "query": "question"}
    _call(EventKind.TOOL_CALL_STARTED, "web_fetch", args)
    identity = next(iter(get_event_stream_state().retained_tools))
    assert "Fetching" in _text(store)
    if outcome == "completed":
        _call(EventKind.TOOL_CALL_COMPLETED, "web_fetch", args, status="ok", text="result")
    elif outcome == "denied":
        _call(EventKind.TOOL_DENIED, "web_fetch", args, text="denied")
    else:
        flush_event_stream_v2()
    assert identity in store.positions
    assert not get_event_stream_state().retained_tools
    assert "Fetching" not in _text(store)
