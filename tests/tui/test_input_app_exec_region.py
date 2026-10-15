from __future__ import annotations

import asyncio
import time

import pytest

from austere.core.tools.flow.policy import PolicySet
from austere.tui import display as v2_display
from austere.tui.adapter import TerminalAdapter
from tests.helpers.tui_input_app import _expand_chip


def test_exec_region_empty_while_idle():
    frontend = TerminalAdapter(PolicySet())
    v2_display.reset_display()
    assert frontend._exec_region() == []


def test_exec_region_supplies_the_owed_blank_when_it_has_nothing_else(recording_console):
    # With no spinner, overlay or panel the region is empty — but the input box
    # renders right below it, and a screen that just printed owes a separating
    # blank. The region is that debt's only settler (D21).
    frontend = TerminalAdapter(PolicySet())
    v2_display.get_display().note_transcript_text()

    assert frontend._exec_region() == [("", "")]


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
        assert "esc stop" in text
    finally:
        display.hide()


def test_execution_row_capitalizes_label_dims_glyph_and_shimmers():
    from austere.tui.live.animation import _execution_row

    frags = _execution_row("working", 3.0)
    # The turning glyph is a dim non-semantic anchor — the semantic
    # in-progress hue is tool blue on `toolbar.running` / the panel pulse.
    assert frags[0][0] == "class:toolbar.spinner"
    assert frags[0][1].endswith(" ")
    text = "".join(fragment for _style, fragment in frags)
    # Leading word capitalized; the rest of the line intact.
    assert "Working" in text and "working" not in text
    assert "esc stop" in text
    # The text beside the glyph carries a per-char fg:#rrggbb shimmer.
    assert frags[1:] and all(style.startswith("fg:#") for style, _t in frags[1:])


def test_exec_region_includes_tool_tail_during_turn(recording_console):
    frontend = TerminalAdapter(PolicySet())
    frontend._turn_active = True
    frontend._turn_started = 0.0
    display = v2_display.get_display()
    display.show_tool_output_lines("bash", ["compiling", "warn"])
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
    display.show_tool_output_lines("bash", ["collecting tests"], command="uv run pytest -q")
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


def test_tool_tail_head_carries_the_explanation(recording_console):
    # The committed block's head already shows the model's explanation
    # (approval_title_suffix); without it here the live face would be the only
    # place that cannot say WHY the command is running.
    from austere.tui.display import ToolTail
    from austere.tui.live.tool_tail import _tool_tail_rows

    rows = _tool_tail_rows(
        ToolTail("bash", (), command="uv run pytest -q", head_suffix="run the suite\nafter the edit"),
        elapsed=3.0,
    )
    head = "".join(text for _style, text in rows[0]).strip()
    # Newlines collapse — the head is one line.
    assert head == "● Bash · run the suite after the edit · 3s"


def test_tool_tail_head_drops_the_output_filler_once_it_says_what_it_shows():
    # `output` exists so a box whose head would otherwise be the bare tool name
    # still says what it is showing. A command line or a head suffix already
    # says it, and only a tool with neither keeps the filler.
    from austere.tui.display import ToolTail
    from austere.tui.live.tool_tail import _tool_tail_rows

    def head(tail: ToolTail) -> str:
        return "".join(text for _style, text in _tool_tail_rows(tail, elapsed=3.0)[0]).strip()

    assert head(ToolTail("explore", (), head_suffix="摸清路径处理")) == "● Explore · 摸清路径处理 · 3s"
    assert head(ToolTail("bash", (), command="uv run pytest")) == "● Bash · 3s"
    assert head(ToolTail("web_search", ())) == "● WebSearch · output · 3s"


def test_tool_tail_head_clips_the_explanation_but_keeps_the_clock(recording_console):
    from austere.tui.display import ToolTail
    from austere.tui.live.tool_tail import _tool_tail_rows

    recording_console.width = 40
    rows = _tool_tail_rows(ToolTail("bash", (), command="make", head_suffix="e" * 200), elapsed=73.0)
    head = "".join(text for _style, text in rows[0])
    # exec region 的 Window 不换行,头行必须自己收窄;但被裁的是无上限的
    # explanation,不是尾巴上的耗时——那个数字正是这行存在的理由。
    assert len(head) <= 40
    assert head.startswith("● Bash · eee")
    assert head.endswith("… · 1m 13s")


def test_tool_tail_output_lines_clip_at_the_terminal_edge(recording_console):
    from austere.tui.display import ToolTail
    from austere.tui.live.tool_tail import _tool_tail_rows

    recording_console.width = 40
    lines = ("o" * 200, "p" * 200)
    rows = _tool_tail_rows(ToolTail("bash", lines, command="make"), elapsed=0.0)
    texts = ["".join(text for _style, text in row) for row in rows]
    # 裸 stdout 同样无上限:⎿ 行与续行都收成 …,不靠终端硬切。
    assert texts[-2].endswith("…") and len(texts[-2]) <= 40
    assert texts[-1].endswith("…") and len(texts[-1]) <= 40


def test_tool_tail_clock_is_the_tools_not_the_turns(recording_console):
    # A turn that has been running for minutes must not make a command that
    # just started look like it has been hanging for minutes.
    frontend = TerminalAdapter(PolicySet())
    frontend._turn_active = True
    frontend._turn_started = time.monotonic() - 300.0
    display = v2_display.get_display()
    display.show_tool_output_lines("bash", ["…"], command="make")
    try:
        text = "".join(fragment for _style, fragment in frontend._exec_region())
        assert "Bash · 0s" in text  # the tool's clock, on the tail head
        assert "5m 0s" in text  # the turn's, still on the spinner row below
    finally:
        display.hide()


def test_live_and_committed_command_wrap_identically(recording_console):
    # The live tail and the committed transcript must render the command the same
    # way — same wrap points, same … truncation — so a narrow terminal or a wide
    # command never reflows on the live→committed handoff.
    from austere.tui.live.tool_tail import _clamped_command_lines
    from austere.tui.tools import ToolRenderContext, get_renderer

    recording_console.width = 24
    command = "uv run pytest " + "tests/tui/test_events.py " * 4

    renderer = get_renderer("bash")
    live = [line.strip() for line in _clamped_command_lines(command, renderer.live_context_max_lines)]

    ctx = ToolRenderContext(name="bash", status="ok", result_text="out\n[exit code: 0]", arguments={"command": command})
    recording_console.print(renderer.render_merged_result(ctx))
    rows = [line.rstrip() for line in recording_console.export_text().splitlines()]
    head_i = next(i for i, line in enumerate(rows) if "Bash" in line)
    branch_i = next(i for i, line in enumerate(rows) if "⎿" in line)
    committed = [line.strip() for line in rows[head_i + 1 : branch_i] if line.strip()]

    assert live == committed
    assert len(live) == 2  # the narrow width forces the two-line clamp in both


def test_live_and_committed_command_share_the_width_cap_on_a_wide_terminal(recording_console):
    # D54: on a terminal wider than the cap both faces wrap at COMMAND_MAX_WIDTH,
    # so the handoff still never reflows.
    from austere.tui.blocks.clamp import COMMAND_MAX_WIDTH
    from austere.tui.live.tool_tail import _clamped_command_lines
    from austere.tui.tools import ToolRenderContext, get_renderer

    recording_console.width = 220
    command = "uv run pytest " + "tests/tui/test_events_invocation_labels.py " * 6

    renderer = get_renderer("bash")
    live = [line.strip() for line in _clamped_command_lines(command, renderer.live_context_max_lines)]

    ctx = ToolRenderContext(name="bash", status="ok", result_text="out\n[exit code: 0]", arguments={"command": command})
    recording_console.print(renderer.render_merged_result(ctx))
    rows = [line.rstrip() for line in recording_console.export_text().splitlines()]
    head_i = next(i for i, line in enumerate(rows) if "Bash" in line)
    branch_i = next(i for i, line in enumerate(rows) if "⎿" in line)
    committed = [line.strip() for line in rows[head_i + 1 : branch_i] if line.strip()]

    assert live == committed
    assert len(live) == 2
    assert all(len(line) <= COMMAND_MAX_WIDTH for line in live)
    assert live[-1].endswith("…")


def test_explore_has_no_identifier_line_live_or_committed(recording_console):
    # The subagent satisfies the same invariant by having nothing to reflow: its
    # summary rides the head and the task has no display slot. Completion hides
    # both progress and the answer; a live-only identifier would be redundant.
    from austere.tui.display import ToolTail
    from austere.tui.live.tool_tail import _tool_tail_rows
    from austere.tui.tools import ToolRenderContext, get_renderer

    args = {"task": "map every path-validation site in the repo", "task_summary": "摸清路径处理"}
    renderer = get_renderer("explore")
    live = [
        "".join(text for _style, text in row)
        for row in _tool_tail_rows(ToolTail("explore", ("→ read_file",), head_suffix="摸清路径处理"), 3.0)
    ]
    assert live[0].strip() == "● Explore · 摸清路径处理 · 3s"
    assert live[1].strip() == "⎿ → read_file"

    ctx = ToolRenderContext(name="explore", status="ok", result_text="paths.py:88", arguments=args)
    recording_console.print(renderer.render_merged_result(ctx))
    rows = [line.rstrip() for line in recording_console.export_text().splitlines() if line.strip()]
    assert "Explore · 摸清路径处理" in rows[0]
    assert len(rows) == 2
    assert rows[1].strip() == "⎿ completed"
    assert "paths.py:88" not in "\n".join(rows)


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
    from austere.tui.display import ToolTail
    from austere.tui.live.tool_tail import _tool_tail_rows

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
    from austere.tui.display import ToolTail
    from austere.tui.live.tool_tail import _tool_tail_rows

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
    assert "esc stop" not in text
    assert "trust" not in text


async def _run_one_tick(frontend: TerminalAdapter) -> None:
    task = asyncio.create_task(frontend._turn_tick())
    await asyncio.sleep(0)
    frontend._turn_active = False
    await task


@pytest.mark.asyncio
async def test_ticker_keeps_repainting_for_background_subagents_after_the_turn():
    # An open subagent group animates (pulsing ●) and counts elapsed, and it
    # outlives the turn that spawned it. Progress events can be tens of seconds
    # apart, so without the ticker the pulse would freeze mid-breath at an idle
    # prompt — reading as hung.
    from austere.app.views import SubagentPanelRow

    frontend = TerminalAdapter(PolicySet())
    _expand_chip(frontend, "subagent")
    frontend.subagent_rows_provider = lambda: (SubagentPanelRow("t1", "running", "map paths", "", 1.0),)
    frontend._begin_turn()
    ticker = frontend._turn_ticker
    assert ticker is not None

    frontend._end_turn()
    await asyncio.sleep(0)
    assert frontend._turn_ticker is ticker and not ticker.done()  # kept alive

    # The last subagent finishing lets the loop exit on its own.
    frontend.subagent_rows_provider = lambda: ()
    await asyncio.wait_for(ticker, timeout=1)
    # A fresh turn starts a new one rather than reusing the finished task.
    frontend._begin_turn()
    assert frontend._turn_ticker is not ticker
    frontend._stop_live_ticker()


def test_expanded_chip_panel_leaves_the_turn_marker_its_own_blank(recording_console):
    # The expanded group is a framed panel in place of the input box (D48),
    # not part of the live region under the marker, so the marker keeps its
    # trailing gap exactly as with collapsed chips.
    from austere.app.views import SubagentPanelRow

    frontend = TerminalAdapter(PolicySet())
    frontend.subagent_rows_provider = lambda: (SubagentPanelRow("t1", "running", "map paths", "", 1.0),)
    _expand_chip(frontend, "subagent")
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend._end_turn()

    assert not v2_display.get_display().owes_transcript_gap()
    assert frontend._exec_region() == []
    assert frontend._background_panel() is not None


def test_collapsed_chips_let_the_turn_marker_keep_its_own_blank(recording_console):
    # Nothing renders below the marker while the groups stay collapsed, so the
    # marker owns its trailing gap rather than deferring it to a panel that
    # never appears.
    from austere.app.views import SubagentPanelRow

    frontend = TerminalAdapter(PolicySet())
    frontend.subagent_rows_provider = lambda: (SubagentPanelRow("t1", "running", "map paths", "", 1.0),)
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend._end_turn()

    assert not v2_display.get_display().owes_transcript_gap()
    assert frontend._exec_region() == []


@pytest.mark.asyncio
async def test_ticker_stops_with_the_turn_when_no_subagents_run():
    frontend = TerminalAdapter(PolicySet())

    class FakeController:
        stop_event = asyncio.Event()

        def invalidate(self):
            pass

    frontend._controller = FakeController()
    frontend._begin_turn()
    ticker = frontend._turn_ticker
    assert ticker is not None
    frontend._end_turn()
    assert frontend._turn_ticker is None
    with pytest.raises(asyncio.CancelledError):
        await ticker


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

    # `_run_one_tick` drives the loop to its natural end, which owes one last
    # repaint (see the ticker); this test is about the ordering inside the body.
    assert calls[-1] == "invalidate"
    assert calls[:-1] == ["flush", "invalidate"]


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

    # The trailing entry is the loop's exit repaint; the body itself added no
    # invalidate, because the flush already repainted the transcript.
    assert calls[-1] == "invalidate"
    assert calls[:-1] == ["flush"]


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
        assert "esc stop" in "".join(fragment for _style, fragment in fragments)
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
    from austere.tui.screens import print_user_message

    display = v2_display.get_display()
    display.reset()
    print_user_message("检查一下")
    assert display.owes_transcript_gap() is True


def test_explore_live_box_renders_read_only_calls_like_the_main_agent(recording_console):
    # 前台探索的进度行是子 run 的工具调用,不是裸 stdout——只读调用因此取主
    # agent 的只读文法,而不是把一串 JSON 摆给用户。开关按工具身份走:同样长相
    # 的 bash 输出原样保留,与 live 头行数工具调用时的纪律一致。
    from austere.tui.display import ToolTail
    from austere.tui.live.tool_tail import _tool_tail_rows

    action = '→ read_file({"file_path": "paths.py", "offset": 1, "limit": 100})'

    def last_row(tail: ToolTail) -> str:
        return "".join(text for _style, text in _tool_tail_rows(tail, elapsed=3.0)[-1]).strip()

    assert last_row(ToolTail("explore", (action,), head_suffix="摸清路径处理")) == "⎿ Reading · paths.py"
    assert last_row(ToolTail("bash", (action,), command="make")) == f"⎿ {action}"


def test_subagent_trail_hangs_every_line_on_its_own_branch(recording_console):
    # 子 run 的行彼此独立(一行一次工具调用),不是一段 stdout 的换行——所以每
    # 条各挂一个 ⎿,与只读 overlay、后台面板给同一批调用的形状一致。真正流输出
    # 的工具仍是一整块:首行 ⎿,续行缩进对齐。
    from austere.tui.display import ToolTail
    from austere.tui.live.tool_tail import _tool_tail_rows

    lines = (
        '→ read_file({"file_path": "snapshot.py"})',
        '→ read_file({"file_path": "plan_file.py"})',
    )
    explore = [
        "".join(text for _style, text in row)
        for row in _tool_tail_rows(ToolTail("explore", lines, head_suffix="盘点持久化层"), elapsed=8.0)
    ]
    assert explore[1:] == ["    ⎿ Reading · snapshot.py", "    ⎿ Reading · plan_file.py"]

    bash = [
        "".join(text for _style, text in row)
        for row in _tool_tail_rows(ToolTail("bash", ("one", "two"), command="make"), 0.0)
    ]
    assert bash[-2:] == ["    ⎿ one", "      two"]
