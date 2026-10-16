from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace

import pytest
from prompt_toolkit.formatted_text import to_formatted_text, to_plain_text

from austere.core.runtime.event import EventKind
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.safety import SafetyReviewResult, SafetyVerdict
from austere.tui import adapter as v2_adapter
from austere.tui.layout import display_tool_name
from austere.tui.stream import flush_event_stream_v2, on_event_v2, reset_event_stream_v2
from austere.tui.stream.state import get_event_stream_state
from austere.tui.theme import GLYPHS, PALETTE
from austere.tui.transcript.model import TranscriptStore
from austere.tui.transcript.render import render_block
from tests.helpers.tui_approval import _frontend, _invocation, _TtyStdin, outside_approval_cases
from tests.helpers.tui_events import _event
from tests.helpers.tui_snapshot.harness import SizedDummyOutput


@contextmanager
def _sized_app(columns: int, rows: int):
    from prompt_toolkit.application import Application
    from prompt_toolkit.application.current import set_app
    from prompt_toolkit.input import DummyInput

    with set_app(Application(input=DummyInput(), output=SizedDummyOutput(columns, rows))):
        yield


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "arguments", "has_rule"),
    [
        ("bash", {"command": "echo hi"}, True),
        ("web_search", {"query": "example"}, True),
        ("web_fetch", {"url": "https://example.com", "query": "example"}, True),
        ("write_file", {"file_path": "x.py", "content": "example"}, False),
        ("update_file", {"file_path": "x.py", "old_string": "old", "new_string": "new"}, False),
        ("exit_plan_mode", {"plan": "example"}, False),
        ("custom_tool", {"input": "example"}, False),
    ],
)
@pytest.mark.parametrize("active_transcript", [False, True])
async def test_approval_boundary_is_the_frame_in_fullscreen_and_the_rule_otherwise(
    recording_console, monkeypatch, name, arguments, has_rule, active_transcript
):
    captured = {}

    async def select(self, title, choices, **kw):
        captured.update(kw)
        return "cancel_to_human"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", select)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    frontend = _frontend()
    if active_transcript:
        monkeypatch.setattr(recording_console, "transcript", frontend.presentation.store)
    await frontend.request_tool_approval(_invocation(name, arguments))
    lines = to_plain_text(captured["header"]).splitlines()
    rule = GLYPHS["section_rule"] * recording_console.width
    # Every approval names its frame; plan review is its own surface. Docked,
    # the tool head is the frame title (D53): name bright, target quiet.
    if name == "exit_plan_mode":
        assert captured["frame_title"] == "plan review"
    elif active_transcript:
        title = captured["frame_title"]
        assert title[0] == ("class:frame.title", display_tool_name(name))
        assert all(style == "class:frame.title.detail" for style, _text in title[1:])
        assert captured["frame_title_fit"] == "tail"
        # ...and the framed body no longer repeats it as a head line.
        assert not lines or not lines[0].strip().startswith(display_tool_name(name))
    else:
        assert captured["frame_title"] == "approval"
    assert captured["danger"] is False
    if active_transcript:
        # The docked frame is the boundary (D47): no hand-drawn rule at all.
        assert rule not in lines
        assert "fixed_header" not in captured
    else:
        # The legacy standalone menu keeps the rule with the panel.
        assert lines.count(rule) == int(has_rule)
        if has_rule:
            assert lines[0] == rule
    assert rule not in recording_console.export_text()


@pytest.mark.asyncio
@pytest.mark.parametrize("dangerous", [False, True])
async def test_a_dangerous_review_colors_the_approval_frame(recording_console, monkeypatch, dangerous):
    captured = {}

    async def select(self, title, choices, **kw):
        captured.update(kw)
        return "cancel_to_human"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", select)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    frontend = _frontend()
    monkeypatch.setattr(recording_console, "transcript", frontend.presentation.store)
    invocation = _invocation()
    if dangerous:
        invocation = replace(
            invocation, safety_review=SafetyReviewResult(verdict=SafetyVerdict.DANGEROUS, reason="risk")
        )
    await frontend.request_tool_approval(invocation)
    assert captured["danger"] is dangerous
    for width in (80, 36, 100):
        recording_console.width = width
        assert GLYPHS["section_rule"] not in to_plain_text(captured["header"])


@pytest.mark.parametrize("danger", [False, True])
def test_the_danger_flag_reaches_the_frame_border(danger):
    from prompt_toolkit.layout import walk
    from prompt_toolkit.layout.containers import Window

    from austere.tui.controls.frame import _BorderLine
    from austere.tui.controls.select import build_select_panel

    panel = build_select_panel("", [("approve", "approve")], framed=True, frame_title="approval", danger=danger)
    borders = [
        window.content
        for window in walk(panel.container, skip_hidden=False)
        if isinstance(window, Window) and isinstance(window.content, _BorderLine)
    ]
    expected = "class:frame.border.danger" if danger else "class:frame.border"
    with _sized_app(80, 24):
        top = borders[0].create_content(40, 1).get_line(0)
    assert top[0][0] == expected
    assert "approval" in "".join(text for _style, text in top)


@pytest.mark.parametrize("no_color", [False, True])
def test_fullscreen_menu_header_keeps_intermediate_color_depth(recording_console, monkeypatch, no_color):
    from rich.rule import Rule

    from austere.tui.menu_header import capture_menu_header

    monkeypatch.delenv("COLORTERM", raising=False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    recording_console.no_color = no_color
    monkeypatch.setattr(recording_console, "transcript", _frontend().presentation.store)
    header = capture_menu_header(
        lambda console: console.print(Rule(style="left_rule.tool", characters=GLYPHS["section_rule"]), margin=False)
    )
    for width in (80, 36, 100):
        recording_console.width = width
        assert to_plain_text(header) == GLYPHS["section_rule"] * width
        styles = [style for style, text in to_formatted_text(header) if text]
        assert styles
        if no_color:
            assert all("#" not in style for style in styles)
        else:
            assert all(PALETTE["subtle"] in style for style in styles)


@pytest.mark.asyncio
async def test_tty_approval_panel_moves_to_menu_header_not_scrollback(recording_console, monkeypatch):
    captured = {}

    async def fake_select(self, title, choices, **kw):
        captured["header"] = kw.get("header")
        return "cancel_to_human"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    await _frontend().request_tool_approval(_invocation())
    out = recording_console.export_text()
    # The panel lives in the dynamic region (menu header), scrollback keeps
    # only the decision record.
    assert captured["header"] is not None
    assert "echo hi" not in out
    assert "● approval · RunBash" in out


@pytest.mark.asyncio
async def test_tty_write_approve_commits_reviewed_panel_after_decision(recording_console, monkeypatch):
    async def fake_select(self, *a, **kw):
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    invocation = ToolInvocation(
        tool_name="write_file",
        arguments={"file_path": "dfs.c", "content": "int main(void) { return 0; }"},
        run_id="run-1",
        node_id="tools",
    )
    await _frontend().request_tool_approval(invocation)
    out = recording_console.export_text()
    # Accepting a write off a transient panel commits the reviewed detail to
    # scrollback; the decision record is silent of "accepted".
    assert "approval · Write" in out
    assert "accepted" not in out
    assert "Write · dfs.c" in out
    assert "int main" in out
    assert out.index("approval · Write") < out.index("Write · dfs.c")


@pytest.mark.asyncio
async def test_tty_write_cancel_does_not_commit_panel(recording_console, monkeypatch):
    async def fake_select(self, *a, **kw):
        return "cancel_to_human"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    invocation = ToolInvocation(
        tool_name="write_file",
        arguments={"file_path": "dfs.c", "content": "int main(void) { return 0; }"},
        run_id="run-1",
        node_id="tools",
    )
    await _frontend().request_tool_approval(invocation)
    out = recording_console.export_text()
    assert "● approval · Write" in out
    assert "int main" not in out


@pytest.mark.asyncio
async def test_tty_oversized_panel_falls_back_to_scrollback(recording_console, monkeypatch):
    captured = {}

    async def fake_select(self, title, choices, **kw):
        captured["header"] = kw.get("header")
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    content = "\n".join(f"line {index}" for index in range(120))
    invocation = ToolInvocation(
        tool_name="write_file",
        arguments={"file_path": "big.txt", "content": content},
        run_id="run-1",
        node_id="tools",
    )
    await _frontend().request_tool_approval(invocation)
    out = recording_console.export_text()
    # Taller than the viewport: reviewed in scrollback (once), no dynamic header.
    assert captured["header"] is None
    assert out.count("line 119") == 1
    assert out.index("Write · big.txt") < out.index("approval · Write")


@pytest.mark.asyncio
async def test_manual_accept_merges_decision_into_deferred_call_head(recording_console, monkeypatch):
    from austere.core.runtime.event import Event, EventKind
    from austere.tui.stream import on_event_v2

    async def fake_select(self, *a, **kw):
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)

    args = {"command": "pwd && ls", "explanation": "验证工作目录"}
    for kind, payload in (
        (EventKind.TOOL_CALL_STARTED, {"name": "bash", "arguments": args}),
        (
            EventKind.POLICY_DECIDED,
            {"decision": "require_approval", "name": "bash", "auto_approved": False},
        ),
    ):
        on_event_v2(Event(run_id="r", step_id="s", node_id="tools", kind=kind, payload=payload))
    # Nothing reaches scrollback before the decision.
    assert recording_console.export_text() == ""

    invocation = ToolInvocation(tool_name="bash", arguments=args, run_id="r", node_id="tools")
    await _frontend().request_tool_approval(invocation)

    # Approved execution call stays held through the run — the command lives in
    # the live toolbar, nothing new reaches scrollback before completion.
    assert "Bash · " not in recording_console.export_text()
    from austere.tui.display import get_display

    tail = get_display().tool_tail()
    assert tail is not None
    assert tail.command == "pwd && ls"

    on_event_v2(
        Event(
            run_id="r",
            step_id="s",
            node_id="tools",
            kind=EventKind.TOOL_CALL_COMPLETED,
            payload={"name": "bash", "arguments": args, "status": "ok", "text": "src\n[exit code: 0]"},
        )
    )
    out = recording_console.export_text()
    head_line = next(line for line in out.splitlines() if "Bash · " in line)
    # Approval is silent: the merged head keeps the explanation, drops "accepted".
    assert "验证工作目录" in head_line
    assert "exit 0" in head_line
    assert "accepted" not in head_line
    assert "pwd && ls" in out
    assert "approval ·" not in out


@pytest.mark.asyncio
async def test_approved_write_shows_reviewed_panel_without_duplicate_path(recording_console, monkeypatch):
    from austere.core.runtime.event import Event, EventKind
    from austere.tui.stream import on_event_v2

    async def fake_select(self, *a, **kw):
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)

    args = {"file_path": "x.py", "content": "print('hi')"}

    def ev(kind, **payload):
        on_event_v2(Event(run_id="r", step_id="s", node_id="tools", kind=kind, payload=payload))

    ev(EventKind.TOOL_CALL_STARTED, name="write_file", arguments=args)
    ev(EventKind.POLICY_DECIDED, decision="require_approval", name="write_file", auto_approved=False)
    invocation = ToolInvocation(tool_name="write_file", arguments=args, run_id="r", node_id="tools")
    await _frontend().request_tool_approval(invocation)
    ev(EventKind.TOOL_CALL_COMPLETED, name="write_file", arguments=args, status="ok", text="ok")

    out = recording_console.export_text()
    # The reviewed panel is the record: the path appears once (panel title), not
    # repeated by a redundant call head, and there is no "accepted"/"ok" ceremony.
    assert out.count("Write · x.py") == 1
    assert "accepted" not in out
    assert "· ok" not in out
    assert "print('hi')" in out
    # The reviewed panel is still committed on accept (transient panel path).
    assert "print('hi')" in out


def _history_text(store):
    return "\n".join(
        "".join(text for _style, text in row) for block in store.blocks for row in render_block(block, 100)
    )


async def _approve_file_history(monkeypatch, name="write_file", *, outside=False, call_id="file-call"):
    async def approve(*_args, **_kwargs):
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", approve)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    if outside:
        invocation = outside_approval_cases()["write-create" if name == "write_file" else "update"]
    else:
        args = {"file_path": "x.py", "content": "new", "old_string": "old", "new_string": "new"}
        invocation = _invocation(name, args)
    invocation = replace(invocation, tool_call_id=call_id)
    on_event_v2(
        _event(EventKind.TOOL_CALL_STARTED, name=name, arguments=invocation.arguments, tool_call_id=call_id)
    )
    on_event_v2(_event(EventKind.POLICY_DECIDED, name=name, decision="require_approval", auto_approved=False))
    await _frontend().request_tool_approval(invocation)
    return invocation


def _complete_file(invocation, status="ok"):
    on_event_v2(
        _event(
            EventKind.TOOL_CALL_COMPLETED,
            name=invocation.tool_name,
            arguments=invocation.arguments,
            tool_call_id=invocation.tool_call_id,
            status=status,
            text="wrote" if status == "ok" else "disk full",
        )
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["write_file", "update_file"])
@pytest.mark.parametrize("status,style", [("ok", "success"), ("error", "danger")])
@pytest.mark.parametrize("outside", [False, True])
@pytest.mark.parametrize("call_id", ["", "file-call"])
async def test_approved_file_marks_original_history_after_completion(
    recording_console, monkeypatch, name, status, style, outside, call_id
):
    store = recording_console.transcript = TranscriptStore()
    invocation = await _approve_file_history(monkeypatch, name, outside=outside, call_id=call_id)
    original = store.blocks[-1]
    before = _history_text(store)
    assert original.objects[0].marker is None
    count = len(store.blocks)

    _complete_file(invocation, status)

    updated = store.blocks[store.positions[original.id]]
    assert updated.version > original.version
    assert updated.objects[0].marker == "●"
    assert updated.objects[0].marker_style == style
    assert original.objects[0].marker is None
    assert not get_event_stream_state().reviewed_writes
    after = _history_text(store)
    assert "outside workspace" not in after
    assert before.strip() in after
    if status == "ok":
        assert len(store.blocks) == count
        assert after.count(display_tool_name(name) + " · ") == 1
    else:
        assert "disk full" in after
        assert store.blocks[-1].objects[0].marker_style == "danger"
    rows = render_block(updated, 100)
    assert any("●" in text and PALETTE[style] in fragment_style for row in rows for fragment_style, text in row)


@pytest.mark.asyncio
async def test_reviewed_file_completion_does_not_recolor_previous_same_arguments(recording_console, monkeypatch):
    store = recording_console.transcript = TranscriptStore()
    first = await _approve_file_history(monkeypatch, call_id="first")
    first_id = store.blocks[-1].id
    _complete_file(first)
    second = await _approve_file_history(monkeypatch, call_id="second")
    second_id = store.blocks[-1].id
    _complete_file(second, "error")
    assert store.blocks[store.positions[first_id]].objects[0].marker_style == "success"
    assert store.blocks[store.positions[second_id]].objects[0].marker_style == "danger"
    assert not get_event_stream_state().reviewed_writes


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["remove", "replace", "new_store", "reset"])
async def test_reviewed_file_lost_record_falls_back_to_result(recording_console, monkeypatch, change):
    store = recording_console.transcript = TranscriptStore()
    invocation = await _approve_file_history(monkeypatch)
    original = store.blocks[-1]
    if change == "remove":
        store.remove({original.id})
    elif change == "replace":
        store.replace(TranscriptStore())
    elif change == "new_store":
        store = recording_console.transcript = TranscriptStore()
        recording_console.print("unrelated")
    else:
        reset_event_stream_v2()
    _complete_file(invocation)
    assert store.blocks[-1].objects[0].marker_style == "success"
    assert "Write · x.py" in _history_text(store)
    assert original.objects[0].marker is None
    assert not get_event_stream_state().reviewed_writes
    if change == "new_store":
        assert store.blocks[0].objects[0].marker is None


@pytest.mark.asyncio
async def test_reviewed_file_keeps_existing_details_when_marked(recording_console, monkeypatch):
    from rich.text import Text

    from austere.tui.console import OutputMargin

    store = recording_console.transcript = TranscriptStore()
    invocation = await _approve_file_history(monkeypatch)
    block_id = store.blocks[-1].id
    store.publish_details(block_id, (OutputMargin(Text("full reviewed details"), 2),))
    _complete_file(invocation)
    details = store.blocks[store.positions[block_id]].details
    assert details[0].renderable.plain == "full reviewed details"
    assert details[0].marker == "●"
    assert details[0].marker_style == "success"


@pytest.mark.asyncio
async def test_reviewed_file_scrollback_fallback_marks_existing_panel(recording_console, monkeypatch):
    store = recording_console.transcript = TranscriptStore()
    monkeypatch.setattr("austere.tui.approval._framed_panel_header", lambda *args, **kwargs: None)
    invocation = await _approve_file_history(monkeypatch)
    original_id = store.blocks[-1].id
    count = len(store.blocks)
    _complete_file(invocation)
    assert len(store.blocks) == count
    assert store.blocks[store.positions[original_id]].objects[0].marker_style == "success"
    assert _history_text(store).count("Write · x.py") == 1


@pytest.mark.asyncio
async def test_denied_reviewed_file_retires_record_without_success(recording_console, monkeypatch):
    store = recording_console.transcript = TranscriptStore()
    invocation = await _approve_file_history(monkeypatch)
    original_id = store.blocks[-1].id
    on_event_v2(
        _event(
            EventKind.TOOL_DENIED,
            name=invocation.tool_name,
            arguments=invocation.arguments,
            tool_call_id=invocation.tool_call_id,
            text="policy denied",
        )
    )
    assert store.blocks[store.positions[original_id]].objects[0].marker_style == "danger"
    assert not get_event_stream_state().reviewed_writes
    assert "denied" in _history_text(store)


@pytest.mark.asyncio
async def test_interrupted_reviewed_file_does_not_turn_green(recording_console, monkeypatch):
    store = recording_console.transcript = TranscriptStore()
    await _approve_file_history(monkeypatch)
    flush_event_stream_v2()
    assert "interrupted" in _history_text(store)
    assert not get_event_stream_state().reviewed_writes
    assert all(getattr(obj, "marker_style", None) != "success" for block in store.blocks for obj in block.objects)
