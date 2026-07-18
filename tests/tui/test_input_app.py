"""ReplInputController + the above-box execution region / status row."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from austere.core.tools.flow.policy import PolicySet
from austere.tui import display as v2_display
from austere.tui.adapter import TerminalAdapter
from austere.tui.input_app import ReplInputController


def _controller() -> ReplInputController:
    return ReplInputController(
        status_row=lambda: [],
        exec_region=lambda: [],
        cycle_approval_mode=lambda: None,
    )


def _bindings(controller: ReplInputController):
    return {binding.keys: binding for binding in controller._app.key_bindings.bindings}


def test_controller_binds_expected_keys():
    keys = _bindings(_controller())
    assert ("c-l",) in keys
    assert ("c-j",) in keys
    assert ("escape",) in keys
    # Double-Esc rollback was removed: it misfired while retracting pending lines.
    assert ("escape", "escape") not in keys


def test_escape_stops_when_no_pending():
    controller = _controller()
    binding = _bindings(controller)[("escape",)]
    binding.handler(SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None)))
    assert controller.stop_event.is_set()


def test_escape_retracts_last_pending_before_stopping():
    controller = _controller()
    controller._submit("first")
    controller._submit("second")
    binding = _bindings(controller)[("escape",)]
    ev = SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None))
    binding.handler(ev)
    assert controller.pending() == ["first"]  # retracted the last one
    assert not controller.stop_event.is_set()
    binding.handler(ev)
    assert controller.pending() == []
    assert not controller.stop_event.is_set()
    binding.handler(ev)  # queue empty -> now it stops
    assert controller.stop_event.is_set()


def test_escape_retract_uses_urgent_redraw_when_safe():
    controller = _controller()
    controller._submit("first")
    binding = _bindings(controller)[("escape",)]
    calls: list[str] = []
    ev = SimpleNamespace(
        app=SimpleNamespace(
            is_running=True,
            _running_in_terminal=False,
            _redraw=lambda: calls.append("redraw"),
            invalidate=lambda: calls.append("invalidate"),
        )
    )

    binding.handler(ev)

    assert controller.pending() == []
    assert calls == ["redraw"]


def test_escape_retract_falls_back_to_invalidate_during_terminal_output():
    controller = _controller()
    controller._submit("first")
    binding = _bindings(controller)[("escape",)]
    calls: list[str] = []
    ev = SimpleNamespace(
        app=SimpleNamespace(
            is_running=True,
            _running_in_terminal=True,
            _redraw=lambda: calls.append("redraw"),
            invalidate=lambda: calls.append("invalidate"),
        )
    )

    binding.handler(ev)

    assert controller.pending() == []
    assert calls == ["invalidate"]


def test_accept_handler_queues_and_clears():
    controller = _controller()
    controller._buffer.text = "hello"
    keep = controller._accept(controller._buffer)
    assert keep is False  # buffer is cleared after accept
    assert controller.pending() == ["hello"]


def test_accept_handler_ignores_blank_input():
    controller = _controller()
    for blank in ("", "   ", "\n", "  \t "):
        controller._buffer.text = blank
        assert controller._accept(controller._buffer) is False
    assert controller.pending() == []  # nothing queued for blank Enter


@pytest.mark.asyncio
async def test_next_submission_returns_queued_text():
    controller = _controller()
    controller._submit("hello")
    assert await controller.next_submission() == "hello"


@pytest.mark.asyncio
async def test_next_submission_drains_in_order_and_clears_pending():
    controller = _controller()
    controller._submit("one")
    controller._submit("two")
    assert await controller.next_submission() == "one"
    assert controller.pending() == ["two"]
    assert await controller.next_submission() == "two"
    assert controller.pending() == []


@pytest.mark.asyncio
async def test_next_submission_reraises_interrupt():
    controller = _controller()
    controller._signal_interrupt(EOFError())
    with pytest.raises(EOFError):
        await controller.next_submission()


def test_pending_fragments_render_indented_marker():
    controller = _controller()
    controller._submit("do a thing")
    text = "".join(fragment for _style, fragment in controller._pending_fragments())
    assert "  > do a thing" in text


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

    live = [line.strip() for line in _clamped_command_lines(command)]

    ctx = ToolRenderContext(
        name="bash", status="ok", result_text="out\n[exit code: 0]", arguments={"command": command}
    )
    recording_console.print(get_renderer("bash").render_merged_result(ctx))
    rows = [line.rstrip() for line in recording_console.export_text().splitlines()]
    head_i = next(i for i, line in enumerate(rows) if "Bash" in line)
    branch_i = next(i for i, line in enumerate(rows) if "⎿" in line)
    committed = [line.strip() for line in rows[head_i + 1 : branch_i] if line.strip()]

    assert live == committed
    assert len(live) == 2  # the narrow width forces the two-line clamp in both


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


def test_format_elapsed_uses_minutes_over_60s():
    from austere.tui.adapter import _format_elapsed

    assert _format_elapsed(0.0) == "0s"
    assert _format_elapsed(59.9) == "59s"
    assert _format_elapsed(60.0) == "1m 0s"
    assert _format_elapsed(190.6) == "3m 10s"


def test_executed_turn_prints_done_marker_to_scrollback(recording_console):
    from austere.tui.adapter import _DONE_WORDS

    frontend = TerminalAdapter(PolicySet())
    frontend._begin_turn()
    frontend.reset_run_events()  # marks a real graph execution
    frontend._end_turn()
    out = recording_console.export_text()
    # The success word is capitalized and rotates through a small set.
    assert any(f"✓ {word.capitalize()}" in out for word in _DONE_WORDS)
    assert "0s" in out
    # The live region is execution-only: nothing lingers after the turn.
    assert frontend._exec_region() == []


def test_stopped_turn_prints_stopped_marker_to_scrollback(recording_console):
    frontend = TerminalAdapter(PolicySet())
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend._turn_outcome = "stopped"
    frontend._end_turn()
    out = recording_console.export_text()
    assert "✕ stopped" in out
    assert "done" not in out


def test_canceled_turn_prints_canceled_marker_to_scrollback(recording_console):
    frontend = TerminalAdapter(PolicySet())
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend._turn_outcome = "canceled"
    frontend._end_turn()
    assert "✕ canceled" in recording_console.export_text()


def test_command_turn_prints_no_done_marker(recording_console):
    # A turn that begins but never runs a graph (a REPL command) prints nothing.
    frontend = TerminalAdapter(PolicySet())
    frontend._begin_turn()  # ticker no-ops without a running loop
    frontend._end_turn()
    assert recording_console.export_text() == ""
    assert frontend._exec_region() == []


def test_signal_interrupt_keeps_active_set():
    # Regression: clearing _active here would freeze the prompt if the REPL
    # continues after KeyboardInterrupt instead of exiting.
    controller = _controller()
    assert controller._active.is_set()
    controller._signal_interrupt(KeyboardInterrupt())
    assert controller._active.is_set()
    assert controller._interrupt_pending is True


def test_ctrl_c_signals_interrupt_and_clears_line():
    controller = _controller()
    controller._buffer.text = "half typed"
    binding = _bindings(controller)[("c-c",)]
    exited: list[dict] = []
    event = SimpleNamespace(
        key_sequence=[SimpleNamespace(key="c-c")],
        app=SimpleNamespace(exit=lambda **kw: exited.append(kw), invalidate=lambda: None),
    )
    binding.handler(event)
    assert controller._buffer.text == ""
    assert controller._interrupt_pending is True
    assert isinstance(controller._interrupt, KeyboardInterrupt)
    assert controller._active.is_set()  # not frozen
    assert exited  # app.exit was called to cycle the loop


def test_ctrl_c_during_turn_requests_stop_instead_of_interrupt():
    turn_active = {"value": True}
    controller = ReplInputController(
        status_row=lambda: [],
        exec_region=lambda: [],
        cycle_approval_mode=lambda: None,
        is_turn_active=lambda: turn_active["value"],
    )
    controller._buffer.text = "half typed"
    binding = _bindings(controller)[("c-c",)]

    def _fail_exit(**_kw):
        raise AssertionError("Ctrl+C during a turn must not exit the prompt app")

    binding.handler(
        SimpleNamespace(
            key_sequence=[SimpleNamespace(key="c-c")],
            app=SimpleNamespace(exit=_fail_exit, invalidate=lambda: None),
        )
    )

    assert controller.stop_event.is_set()
    assert controller._interrupt_pending is False
    assert controller._buffer.text == "half typed"  # typed-ahead input survives

    # Idle again: Ctrl+C falls back to the interrupt path.
    turn_active["value"] = False
    exited: list[dict] = []
    binding.handler(
        SimpleNamespace(
            key_sequence=[SimpleNamespace(key="c-c")],
            app=SimpleNamespace(exit=lambda **kw: exited.append(kw), invalidate=lambda: None),
        )
    )
    assert controller._interrupt_pending is True
    assert isinstance(controller._interrupt, KeyboardInterrupt)
    assert exited


def test_ctrl_d_during_turn_keeps_eof_semantics():
    controller = ReplInputController(
        status_row=lambda: [],
        exec_region=lambda: [],
        cycle_approval_mode=lambda: None,
        is_turn_active=lambda: True,
    )
    binding = _bindings(controller)[("c-d",)]
    exited: list[dict] = []
    binding.handler(
        SimpleNamespace(
            key_sequence=[SimpleNamespace(key="c-d")],
            app=SimpleNamespace(exit=lambda **kw: exited.append(kw), invalidate=lambda: None),
        )
    )
    assert not controller.stop_event.is_set()
    assert controller._interrupt_pending is True
    assert isinstance(controller._interrupt, EOFError)
    assert exited


def test_bottom_toolbar_has_no_execution_status_when_idle():
    frontend = TerminalAdapter(PolicySet())
    v2_display.reset_display()
    text = "".join(fragment for _style, fragment in frontend._bottom_toolbar())
    assert "Esc stop" not in text
    assert "trust" not in text


@pytest.mark.asyncio
async def test_wait_for_stop_signal_without_controller_blocks():
    frontend = TerminalAdapter(PolicySet())
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(frontend.wait_for_stop_signal(), timeout=0.05)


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


async def _run_one_tick(frontend: TerminalAdapter) -> None:
    task = asyncio.create_task(frontend._turn_tick())
    await asyncio.sleep(0)
    frontend._turn_active = False
    await task


class _TtyStdin:
    def isatty(self) -> bool:
        return True


@pytest.mark.asyncio
async def test_esc_after_begin_turn_is_honored(monkeypatch):
    # An Esc landing between _begin_turn() and wait_for_stop_signal() must stop.
    monkeypatch.setattr("austere.tui.adapter.sys.stdin", _TtyStdin())
    frontend = TerminalAdapter(PolicySet())
    frontend._controller = _controller()
    frontend._begin_turn()
    try:
        frontend._controller.stop_event.set()  # Esc right after submitting
        signal = await asyncio.wait_for(frontend.wait_for_stop_signal(), timeout=1)
        assert signal.reason
        assert frontend._turn_outcome == "stopped"
    finally:
        frontend._end_turn()


@pytest.mark.asyncio
async def test_idle_esc_is_discarded_at_turn_start(monkeypatch):
    # An Esc pressed while idle (before the turn) must NOT auto-stop the next turn.
    monkeypatch.setattr("austere.tui.adapter.sys.stdin", _TtyStdin())
    frontend = TerminalAdapter(PolicySet())
    frontend._controller = _controller()
    frontend._controller.stop_event.set()  # stale idle Esc
    frontend._begin_turn()  # clears it
    try:
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(frontend.wait_for_stop_signal(), timeout=0.05)
    finally:
        frontend._end_turn()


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


def test_user_echo_marks_blankless_transcript_end(recording_console):
    from austere.tui.renderer import print_user_message

    display = v2_display.get_display()
    display.reset()
    print_user_message("检查一下")
    assert display.owes_transcript_gap() is True
