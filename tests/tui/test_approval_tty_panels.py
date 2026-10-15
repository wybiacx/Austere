from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace

import pytest
from prompt_toolkit.formatted_text import to_formatted_text, to_plain_text

from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.safety import SafetyReviewResult, SafetyVerdict
from austere.tui import adapter as v2_adapter
from austere.tui.layout import display_tool_name
from austere.tui.theme import GLYPHS, PALETTE
from tests.helpers.tui_approval import _frontend, _invocation, _TtyStdin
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
