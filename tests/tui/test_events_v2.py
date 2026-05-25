"""Regression tests for tui/events_v2.py — v2 typed Event rendering."""

import pytest

from core_v2.runtime.event import Event, EventKind
from tui import events_v2


def _event(kind: EventKind, *, node_id: str = "llm", **payload) -> Event:
    return Event(run_id="run-1", step_id="step-1", node_id=node_id, kind=kind, payload=payload)


def _collect_text(fragments_calls: list) -> str:
    """Flatten all (style, text) fragments across calls into one string."""
    return "".join(text for call in fragments_calls for _style, text in call)


@pytest.fixture(autouse=True)
def reset_stream():
    events_v2.reset_event_stream_v2()
    yield
    events_v2.reset_event_stream_v2()


@pytest.fixture
def fragments(monkeypatch):
    """Capture every print_fragments call instead of writing to stdout."""
    calls: list = []
    monkeypatch.setattr(events_v2, "print_fragments", lambda parts: calls.append(list(parts)))
    return calls


def test_text_delta_renders_through_markdown_stream(monkeypatch):
    seen = []
    monkeypatch.setattr(events_v2, "render_markdown_delta", lambda text: seen.append(text))

    events_v2.on_event_v2(_event(EventKind.TEXT_DELTA, text="hello"))

    assert seen == ["hello"]


def test_compact_text_delta_bypasses_markdown_stream(monkeypatch, capfd):
    monkeypatch.setattr(events_v2, "render_markdown_delta", lambda text: pytest.fail("should not enter md stream"))

    events_v2.on_event_v2(_event(EventKind.TEXT_DELTA, node_id="compact", text="abc"))

    # compact 用普通 print，可被 capfd 捕获
    assert "abc" in capfd.readouterr().out


def test_thinking_delta_is_hidden(capfd):
    events_v2.on_event_v2(_event(EventKind.THINKING_DELTA, text="reasoning"))

    assert capfd.readouterr().out == ""


def test_text_to_non_delta_flushes_markdown(monkeypatch, fragments):
    flush_calls = []
    monkeypatch.setattr(events_v2, "flush_markdown_stream", lambda: flush_calls.append("flush"))
    monkeypatch.setattr(events_v2, "render_markdown_delta", lambda text: None)

    events_v2.on_event_v2(_event(EventKind.TEXT_DELTA, text="x"))
    events_v2.on_event_v2(_event(EventKind.TOOL_CALL_STARTED, name="calculator", arguments={"expression": "1+1"}))

    assert "flush" in flush_calls


def test_gate_node_lifecycle_is_silent(fragments, capfd):
    events_v2.on_event_v2(_event(EventKind.NODE_STARTED, node_id="gate"))
    events_v2.on_event_v2(_event(EventKind.NODE_COMPLETED, node_id="gate"))

    assert fragments == []
    assert capfd.readouterr().out == ""


def test_compact_node_lifecycle_is_visible(fragments):
    events_v2.on_event_v2(_event(EventKind.NODE_STARTED, node_id="compact"))
    events_v2.on_event_v2(_event(EventKind.NODE_COMPLETED, node_id="compact"))

    text = _collect_text(fragments)
    assert "compact" in text
    assert "summarizing" in text
    assert "done" in text


def test_policy_allow_is_silent(fragments):
    events_v2.on_event_v2(_event(
        EventKind.POLICY_DECIDED, decision="allow", name="calculator", reason="", rule=""
    ))
    assert fragments == []


def test_policy_deny_is_rendered(fragments):
    events_v2.on_event_v2(_event(
        EventKind.POLICY_DECIDED, decision="deny", name="bash", reason="not allowed", rule="r1"
    ))
    text = _collect_text(fragments)
    assert "Policy denied" in text
    assert "bash" in text
    assert "not allowed" in text


def test_policy_require_approval_is_rendered_as_review_required(fragments):
    events_v2.on_event_v2(_event(
        EventKind.POLICY_DECIDED,
        decision="require_approval",
        name="update_file",
        reason="This action can modify files.",
        rule="write",
    ))
    text = _collect_text(fragments)
    assert "Review required" in text
    assert "update_file" in text
    assert "This action can modify files." in text
    assert "Policy require_approval" not in text


def test_tool_call_started_formats_call(fragments):
    events_v2.on_event_v2(_event(
        EventKind.TOOL_CALL_STARTED, name="calculator", arguments={"expression": "1+1"}
    ))
    text = _collect_text(fragments)
    assert "Calculating" in text
    assert "1+1" in text
    assert "Tool Call" not in text
    assert "╭─" in text
    assert "│ " in text
    assert "╰" in text


def test_read_file_call_shows_behavior_only(fragments):
    events_v2.on_event_v2(_event(
        EventKind.TOOL_CALL_STARTED, name="read_file", arguments={"path": "README.md"}
    ))

    text = _collect_text(fragments)
    assert "Reading file" in text
    assert "README.md" in text
    assert "Tool Call" not in text


def test_read_file_success_result_is_silent(fragments):
    events_v2.on_event_v2(_event(
        EventKind.TOOL_CALL_COMPLETED,
        name="read_file",
        status="ok",
        text="[1:2 of 2 lines]\nsecret content",
    ))

    assert fragments == []


def test_list_directory_success_result_is_silent(fragments):
    events_v2.on_event_v2(_event(
        EventKind.TOOL_CALL_COMPLETED,
        name="list_directory",
        status="ok",
        text='{"entries": [{"name": "src"}]}',
    ))

    assert fragments == []


def test_bash_result_remains_visible(fragments):
    events_v2.on_event_v2(_event(
        EventKind.TOOL_CALL_COMPLETED,
        name="bash",
        status="ok",
        text="hello\n[exit code: 0]",
    ))

    text = _collect_text(fragments)
    assert "Command output [exit 0]" in text
    assert "hello" in text
    assert "Tool Result" not in text


def test_write_file_tool_call_started_renders_content(fragments):
    events_v2.on_event_v2(_event(
        EventKind.TOOL_CALL_STARTED,
        name="write_file",
        arguments={"path": "note.md", "content": "# Title\nhello"},
    ))

    text = _collect_text(fragments)
    assert "Writing file" in text
    assert "note.md" in text
    assert "write_file content for note.md" in text
    assert "Tool Call" not in text
    assert "# Title" in text
    assert "hello" in text


def test_write_file_content_preview_limits_lines(fragments):
    content = "\n".join(f"line {i}" for i in range(1, 23))
    events_v2.on_event_v2(_event(
        EventKind.TOOL_CALL_STARTED,
        name="write_file",
        arguments={"path": "long.txt", "content": content},
    ))

    text = _collect_text(fragments)
    assert "line 1" in text
    assert "line 20" in text
    assert "line 21" not in text
    assert "... (2 more lines)" in text


def test_update_file_tool_call_started_renders_summary_only(fragments):
    events_v2.on_event_v2(_event(
        EventKind.TOOL_CALL_STARTED,
        name="update_file",
        arguments={"path": "note.txt", "old_text": "hello\nworld", "new_text": "hello\nthere"},
    ))

    text = _collect_text(fragments)
    assert "Updating file" in text
    assert "note.txt" in text
    assert "update_file replacement for note.txt" not in text
    assert "Tool Call" not in text
    assert "--- old_text" not in text
    assert "+++ new_text" not in text
    assert "-world" not in text
    assert "+there" not in text


def test_update_file_tool_call_started_does_not_render_missing_arguments(fragments):
    events_v2.on_event_v2(_event(
        EventKind.TOOL_CALL_STARTED,
        name="update_file",
        arguments={"old_text": "Algorithm  Time\nrow"},
    ))

    text = _collect_text(fragments)
    assert "Updating file" in text
    assert "Tool Call" not in text
    assert "update_file invalid arguments" not in text
    assert "missing path, new_text" not in text
    assert "old_text:" not in text


def test_update_file_tool_call_completed_renders_summary_without_diff(fragments):
    result = "\n".join([
        "Successfully updated /tmp/note.txt: 1 replacement(s), 11 -> 11 chars",
        "--- /tmp/note.txt (before)",
        "+++ /tmp/note.txt (after)",
        "@@ -1,2 +1,2 @@",
        " hello",
        "-world",
        "+there",
    ])
    events_v2.on_event_v2(_event(
        EventKind.TOOL_CALL_COMPLETED,
        name="update_file",
        status="ok",
        text=result,
    ))

    text = _collect_text(fragments)
    assert "Successfully updated /tmp/note.txt" in text
    assert "File updated" in text
    assert "Tool Result" not in text
    assert "update_file applied diff" not in text
    assert "@@ -1,2 +1,2 @@" not in text
    assert "-world" not in text
    assert "+there" not in text


def test_update_file_tool_call_completed_renders_error_without_diff(fragments):
    result = "\n".join([
        "Error: Error executing tool update_file: 2 validation errors for update_file",
        "path",
        "  Field required",
        "new_text",
        "  Field required",
    ])
    events_v2.on_event_v2(_event(
        EventKind.TOOL_CALL_COMPLETED,
        name="update_file",
        status="error",
        text=result,
    ))

    text = _collect_text(fragments)
    assert "Update failed" in text
    assert "Tool Result" not in text
    assert "validation errors for update_file" in text
    assert "path" in text
    assert "new_text" in text


def test_tool_call_completed_with_ok_status(fragments):
    events_v2.on_event_v2(_event(
        EventKind.TOOL_CALL_COMPLETED, name="calculator", status="ok", text="2"
    ))
    text = _collect_text(fragments)
    assert "Calculation" in text
    assert "Tool Result" not in text
    assert "2" in text
    assert "╭─" in text
    assert "│ " in text
    assert "╰" in text


def test_tool_call_completed_with_exit_code(fragments):
    events_v2.on_event_v2(_event(
        EventKind.TOOL_CALL_COMPLETED,
        name="bash",
        status="ok",
        text="hello\n[exit code: 0]",
    ))
    text = _collect_text(fragments)
    assert "Command output [exit 0]" in text
    assert "Tool Result" not in text
    assert "hello" in text
    assert "╭─" in text
    assert "│ " in text
    assert "╰" in text


def test_tool_call_completed_with_denied_status(fragments):
    events_v2.on_event_v2(_event(
        EventKind.TOOL_CALL_COMPLETED, name="bash", status="denied", text="user denied"
    ))
    text = _collect_text(fragments)
    assert "Action denied" in text
    assert "Tool Denied" not in text
    assert "user denied" in text
    assert "╭─" in text
    assert "│ " in text
    assert "╰" in text


def test_node_failed_renders_error(fragments):
    events_v2.on_event_v2(_event(EventKind.NODE_FAILED, node_id="tools", error="ValueError: bad"))
    text = _collect_text(fragments)
    assert "Node Failed" in text
    assert "tools" in text
    assert "ValueError: bad" in text


def test_content_event_is_silent_to_avoid_duplicate_with_text_delta(monkeypatch, fragments, capfd):
    """v2 LLMNode 在流式输出 TEXT_DELTA 之后还会 emit CONTENT 携带完整文本。
    TUI 必须忽略 CONTENT，否则会和已渲染的 markdown stream 重复打印。"""
    md_calls: list = []
    monkeypatch.setattr(events_v2, "render_markdown_delta", lambda text: md_calls.append(text))

    events_v2.on_event_v2(_event(EventKind.TEXT_DELTA, text="hello world"))
    events_v2.on_event_v2(_event(EventKind.CONTENT, text="hello world"))

    assert md_calls == ["hello world"]
    assert fragments == []
    assert capfd.readouterr().out.strip() == ""


def test_run_completed_flushes_markdown(monkeypatch):
    calls = []
    monkeypatch.setattr(events_v2, "flush_markdown_stream", lambda: calls.append("flush"))

    events_v2.on_event_v2(_event(EventKind.RUN_COMPLETED, node_id=""))

    assert calls == ["flush"]


def test_reset_event_stream_clears_last_kind(monkeypatch):
    monkeypatch.setattr(events_v2, "render_markdown_delta", lambda text: None)
    monkeypatch.setattr(events_v2, "flush_markdown_stream", lambda: None)
    events_v2.on_event_v2(_event(EventKind.TEXT_DELTA, text="x"))
    assert getattr(events_v2.on_event_v2, "_last_kind", None) is not None

    events_v2.reset_event_stream_v2()

    assert not hasattr(events_v2.on_event_v2, "_last_kind")


@pytest.mark.asyncio
async def test_on_tool_approval_v2_auto_mode_skips_prompt():
    from core_v2.tools.invocation import ToolInvocation
    from tui.style import set_ui_status

    set_ui_status(approval_auto=True)
    try:
        invocation = ToolInvocation(
            tool_name="bash",
            arguments={"command": "ls"},
            run_id="r1",
            node_id="tools",
        )
        result = await events_v2.on_tool_approval_v2(invocation)
    finally:
        set_ui_status(approval_auto=False)

    assert result.approved is True


@pytest.mark.asyncio
async def test_on_tool_approval_v2_renders_update_file_diff(monkeypatch, fragments):
    from core_v2.tools.invocation import ToolInvocation

    async def fake_select_prompt(_title, _choices):
        return "deny"

    monkeypatch.setattr(events_v2, "select_prompt", fake_select_prompt)
    monkeypatch.setattr(events_v2, "flush_markdown_stream", lambda: None)
    invocation = ToolInvocation(
        tool_name="update_file",
        arguments={"path": "note.txt", "old_text": "old", "new_text": "new"},
        run_id="r1",
        node_id="tools",
    )

    result = await events_v2.on_tool_approval_v2(invocation)

    text = _collect_text(fragments)
    assert result.approved is False
    assert "Review action" in text
    assert "update_file replacement for note.txt" in text
    assert "-old" in text
    assert "+new" in text


@pytest.mark.asyncio
async def test_on_tool_approval_v2_renders_full_update_file_diff(monkeypatch, fragments):
    from core_v2.tools.invocation import ToolInvocation

    async def fake_select_prompt(_title, _choices):
        return "deny"

    old_lines = [f"line {i}" for i in range(1, 55)]
    new_lines = old_lines.copy()
    new_lines[53] = "line 54 changed with " + ("x" * 140)
    monkeypatch.setattr(events_v2, "select_prompt", fake_select_prompt)
    monkeypatch.setattr(events_v2, "flush_markdown_stream", lambda: None)
    invocation = ToolInvocation(
        tool_name="update_file",
        arguments={
            "path": "long.txt",
            "old_text": "\n".join(old_lines),
            "new_text": "\n".join(new_lines),
        },
        run_id="r1",
        node_id="tools",
    )

    result = await events_v2.on_tool_approval_v2(invocation)

    text = _collect_text(fragments)
    assert result.approved is False
    assert " line 1" in text
    assert "-line 54" in text
    assert "+line 54 changed with " + ("x" * 140) in text
    assert "... (" not in text
    assert "..." not in text


@pytest.mark.asyncio
async def test_on_tool_approval_v2_renders_update_file_missing_args(monkeypatch, fragments):
    from core_v2.tools.invocation import ToolInvocation

    async def fake_select_prompt(_title, _choices):
        return "deny"

    monkeypatch.setattr(events_v2, "select_prompt", fake_select_prompt)
    monkeypatch.setattr(events_v2, "flush_markdown_stream", lambda: None)
    invocation = ToolInvocation(
        tool_name="update_file",
        arguments={"old_text": "old"},
        run_id="r1",
        node_id="tools",
    )

    result = await events_v2.on_tool_approval_v2(invocation)

    text = _collect_text(fragments)
    assert result.approved is False
    assert "update_file invalid arguments" in text
    assert "missing path, new_text" in text
