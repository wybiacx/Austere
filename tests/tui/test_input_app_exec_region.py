from __future__ import annotations

import asyncio

import pytest

from austere.core.tools.flow.policy import PolicySet
from austere.tui import display as v2_display
from austere.tui.adapter import TerminalAdapter


def test_exec_region_empty_while_idle():
    frontend = TerminalAdapter(PolicySet())
    v2_display.reset_display()
    assert frontend._exec_region() == []


def test_exec_region_empty_when_turn_inactive_even_if_streaming(recording_console):
    frontend = TerminalAdapter(PolicySet())
    v2_display.get_display().feed_markdown("hi")
    try:
        assert frontend._exec_region() == []  # spinner only shows during a turn
    finally:
        v2_display.get_display().hide()


def test_exec_region_shows_spinner_during_turn(recording_console):
    frontend = TerminalAdapter(PolicySet())
    frontend._turn_active = True
    frontend._turn_started = 0.0
    display = v2_display.get_display()
    display.feed_markdown("hi")
    try:
        text = "".join(fragment for _style, fragment in frontend._exec_region())
        assert "Esc stop" in text
    finally:
        display.hide()


def test_execution_row_capitalizes_label_dims_glyph_and_shimmers():
    from austere.tui.adapter import _execution_row

    frags = _execution_row("working", 3.0)
    # The turning glyph is a dim anchor — not the bright accent spinner class.
    assert frags[0][0] == "class:toolbar.spinner.dim"
    assert frags[0][1].endswith(" ")
    text = "".join(fragment for _style, fragment in frags)
    # Leading word capitalized; the rest of the line intact.
    assert "Working" in text and "working" not in text
    assert "Esc stop" in text
    # The text beside the glyph carries a per-char fg:#rrggbb shimmer.
    assert frags[1:] and all(style.startswith("fg:#") for style, _t in frags[1:])


def test_exec_region_includes_tool_tail_during_turn(recording_console):
    frontend = TerminalAdapter(PolicySet())
    frontend._turn_active = True
    frontend._turn_started = 0.0
    display = v2_display.get_display()
    display.show_tool_output_lines("bash", [("stdout", "compiling"), ("stderr", "warn")])
    try:
        text = "".join(fragment for _style, fragment in frontend._exec_region())
        assert "compiling" in text
        # stderr renders like stdout — no "[stderr]" marker.
        assert "warn" in text
        assert "[stderr]" not in text
        assert "Running" in text
    finally:
        display.hide()


def test_exec_region_tail_head_shows_running_command(recording_console):
    frontend = TerminalAdapter(PolicySet())
    frontend._turn_active = True
    frontend._turn_started = 0.0
    display = v2_display.get_display()
    display.show_tool_output_lines("bash", [("stdout", "collecting tests")], command="uv run pytest -q")
    try:
        text = "".join(fragment for _style, fragment in frontend._exec_region())
        # The command lives on its own line (mirroring the committed block), the
        # head is just the tool name — not folded into `Bash · <command>`.
        assert "uv run pytest -q" in text
        assert "Bash · uv run pytest -q" not in text
        assert "Bash · output" not in text
        assert "collecting tests" in text
    finally:
        display.hide()


def test_live_and_committed_command_wrap_identically(recording_console):
    # The live tail and the committed transcript must render the command the same
    # way — same wrap points, same … truncation — so a narrow terminal or a wide
    # command never reflows on the live→committed handoff.
    from austere.tui.adapter import _clamped_command_lines
    from austere.tui.tool_renderers import ToolRenderContext, get_renderer

    recording_console.width = 24
    command = "uv run pytest " + "tests/tui/test_events.py " * 4

    renderer = get_renderer("bash")
    live = [line.strip() for line in _clamped_command_lines(command, renderer.live_context_max_lines)]

    ctx = ToolRenderContext(
        name="bash", status="ok", result_text="out\n[exit code: 0]", arguments={"command": command}
    )
    recording_console.print(renderer.render_merged_result(ctx))
    rows = [line.rstrip() for line in recording_console.export_text().splitlines()]
    head_i = next(i for i, line in enumerate(rows) if "Bash" in line)
    branch_i = next(i for i, line in enumerate(rows) if "⎿" in line)
    committed = [line.strip() for line in rows[head_i + 1 : branch_i] if line.strip()]

    assert live == committed
    assert len(live) == 2  # the narrow width forces the two-line clamp in both


def test_live_and_committed_explore_task_wrap_identically(recording_console):
    # Same invariant for the exploration subagent, whose identifier line is the
    # task and whose budget is one line — live and committed read that budget
    # from the same renderer, so they cannot disagree.
    from austere.tui.adapter import _clamped_command_lines
    from austere.tui.tool_renderers import ToolRenderContext, get_renderer

    recording_console.width = 24
    task = "map every path-validation site in the repo and say what gates it"

    renderer = get_renderer("explore")
    live = [line.strip() for line in _clamped_command_lines(task, renderer.live_context_max_lines)]

    ctx = ToolRenderContext(name="explore", status="ok", result_text="paths.py:88", arguments={"task": task})
    recording_console.print(renderer.render_merged_result(ctx))
    rows = [line.rstrip() for line in recording_console.export_text().splitlines()]
    head_i = next(i for i, line in enumerate(rows) if "Explore" in line)
    branch_i = next(i for i, line in enumerate(rows) if "⎿" in line)
    committed = [line.strip() for line in rows[head_i + 1 : branch_i] if line.strip()]

    assert live == committed
    assert len(live) == 1
    assert live[0].endswith("…")


def _tail_command_text(rows) -> str:
    # Everything below the bare tool-name head, before the ⎿ output branch.
    command_rows = []
    for row in rows[1:]:
        text = "".join(t for _s, t in row)
        if "⎿" in text:
            break
        if text.strip():
            command_rows.append(text.strip())
    return " ".join(command_rows)


def test_tool_tail_multiline_command_collapses_and_keeps_all_tokens(recording_console):
    from austere.tui.adapter import _tool_tail_rows
    from austere.tui.display import ToolTail

    recording_console.width = 60
    # A short multi-line script must NOT lose its trailing `done`: newlines
    # collapse to single spaces before the two-line clamp, so every token stays.
    command = 'for f in *.txt; do\n  wc -l "$f"\ndone'
    rows = _tool_tail_rows(ToolTail("bash", (), command=command), elapsed=0.0)
    text = _tail_command_text(rows)
    assert "\n" not in text
    assert 'do wc -l "$f" done' in text  # collapsed, contiguous, nothing dropped
    assert not text.endswith("…")  # short enough that no truncation is needed


def test_tool_tail_rows_clamp_long_command_to_two_lines(recording_console):
    from austere.tui.adapter import _tool_tail_rows
    from austere.tui.display import ToolTail

    recording_console.width = 40
    command = "echo " + "x" * 200
    rows = _tool_tail_rows(ToolTail("bash", (), command=command), elapsed=0.0)
    # Head (row 0) is the bare tool name; the command occupies at most two
    # width-wrapped lines below it, the last cropped with an ellipsis.
    command_rows = [r for r in rows[1:] if "".join(t for _s, t in r).strip()]
    command_lines = ["".join(t for _s, t in r) for r in command_rows]
    assert 1 <= len(command_lines) <= 2
    assert all("\n" not in line for line in command_lines)
    assert command_lines[-1].rstrip().endswith("…")


def test_bottom_toolbar_has_no_execution_status_when_idle():
    frontend = TerminalAdapter(PolicySet())
    v2_display.reset_display()
    text = "".join(fragment for _style, fragment in frontend._bottom_toolbar())
    assert "Esc stop" not in text
    assert "trust" not in text


async def _run_one_tick(frontend: TerminalAdapter) -> None:
    task = asyncio.create_task(frontend._turn_tick())
    await asyncio.sleep(0)
    frontend._turn_active = False
    await task


@pytest.mark.asyncio
async def test_turn_tick_flushes_deferred_markdown_before_invalidating(monkeypatch):
    frontend = TerminalAdapter(PolicySet())
    calls: list[str] = []

    class FakeController:
        def invalidate(self):
            calls.append("invalidate")

    display = v2_display.get_display()
    monkeypatch.setattr(display, "flush_deferred_markdown", lambda: calls.append("flush"))
    frontend._controller = FakeController()
    frontend._turn_active = True

    await asyncio.wait_for(_run_one_tick(frontend), timeout=1)

    assert calls == ["flush", "invalidate"]


@pytest.mark.asyncio
async def test_turn_tick_skips_extra_invalidate_after_transcript_flush(monkeypatch):
    frontend = TerminalAdapter(PolicySet())
    calls: list[str] = []

    class FakeController:
        def invalidate(self):
            calls.append("invalidate")

    display = v2_display.get_display()
    monkeypatch.setattr(display, "flush_deferred_markdown", lambda: calls.append("flush") or True)
    frontend._controller = FakeController()
    frontend._turn_active = True

    await asyncio.wait_for(_run_one_tick(frontend), timeout=1)

    assert calls == ["flush"]


def test_exec_region_adds_gap_after_blankless_tool_line(recording_console):
    """紧凑工具行(无尾随空行)之后,spinner 自带一行前导空行。"""
    frontend = TerminalAdapter(PolicySet())
    frontend._turn_active = True
    frontend._turn_started = 0.0
    display = v2_display.get_display()
    display.transcript_gap_before_tool(compact=True)  # 模拟一条紧凑工具行落盘
    try:
        fragments = frontend._exec_region()
        assert fragments[0] == ("", "\n")  # leading blank row
        assert "Esc stop" in "".join(fragment for _style, fragment in fragments)
    finally:
        display.reset()


def test_exec_region_no_double_gap_after_flushed_blank(recording_console):
    """流收尾已真打过空行(tail 清零)时,spinner 不再叠加空行。"""
    frontend = TerminalAdapter(PolicySet())
    frontend._turn_active = True
    frontend._turn_started = 0.0
    display = v2_display.get_display()
    display.reset()  # tail == "" : transcript ends on a real blank
    fragments = frontend._exec_region()
    assert fragments and fragments[0] != ("", "\n")


def test_exec_region_no_double_gap_before_read_batch_after_stream(recording_console):
    """流式正文收尾后,read batch overlay 上方不叠加第二行空行。

    streaming hide() 已给 scrollback 留了一行真实空行(tail=""),此时 spinner
    虽是 thinking,但 overlay 才是紧贴 transcript 的顶行,前导空行只由 owes 决定。
    """
    from austere.tui.display import ReadBatchView

    frontend = TerminalAdapter(PolicySet())
    frontend._turn_active = True
    frontend._turn_started = 0.0
    display = v2_display.get_display()
    display.reset()  # tail == "" : transcript ends on a real blank
    display.show_thinking()  # spinner kind == "thinking"
    display.show_read_batch(ReadBatchView(summary=(("file", 1),), recent=("read foo.py",)))
    try:
        assert display.owes_transcript_gap() is False
        fragments = frontend._exec_region()
        assert fragments and fragments[0] != ("", "\n")  # no stacked blank
    finally:
        display.reset()


def test_user_echo_marks_blankless_transcript_end(recording_console):
    from austere.tui.renderer import print_user_message

    display = v2_display.get_display()
    display.reset()
    print_user_message("检查一下")
    assert display.owes_transcript_gap() is True
