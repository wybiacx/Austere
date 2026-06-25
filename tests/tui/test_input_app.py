"""ReplInputController + the above-box execution region / status row."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from austere.core.tools.flow.policy import PolicySet
from austere.tui import display as v2_display
from austere.tui.frontend import TerminalFrontend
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
    frontend = TerminalFrontend(PolicySet())
    v2_display.reset_display()
    assert frontend._exec_region() == []


def test_exec_region_empty_when_turn_inactive_even_if_streaming(recording_console):
    frontend = TerminalFrontend(PolicySet())
    v2_display.get_display().feed_markdown("hi")
    try:
        assert frontend._exec_region() == []  # spinner only shows during a turn
    finally:
        v2_display.get_display().hide()


def test_exec_region_shows_spinner_during_turn(recording_console):
    frontend = TerminalFrontend(PolicySet())
    frontend._turn_active = True
    frontend._turn_started = 0.0
    display = v2_display.get_display()
    display.feed_markdown("hi")
    try:
        text = "".join(fragment for _style, fragment in frontend._exec_region())
        assert "Esc stop" in text
    finally:
        display.hide()


def test_exec_region_includes_tool_tail_during_turn(recording_console):
    frontend = TerminalFrontend(PolicySet())
    frontend._turn_active = True
    frontend._turn_started = 0.0
    display = v2_display.get_display()
    display.show_tool_output_lines("bash", [("stdout", "compiling"), ("stderr", "warn")])
    try:
        text = "".join(fragment for _style, fragment in frontend._exec_region())
        assert "compiling" in text
        assert "[stderr] warn" in text
        assert "running" in text
    finally:
        display.hide()


def test_exec_region_shows_done_after_a_turn():
    frontend = TerminalFrontend(PolicySet())
    # Before any turn: nothing.
    assert frontend._exec_region() == []
    # After a turn ends, a static done marker with the elapsed time persists.
    frontend._last_turn_elapsed = 12.7
    text = "".join(fragment for _style, fragment in frontend._exec_region())
    assert "✓" in text
    assert "done" in text
    assert "12s" in text  # no decimals
    assert "12.7s" not in text
    assert "Esc stop" not in text  # turn is over


def test_format_elapsed_uses_minutes_over_60s():
    from austere.tui.frontend import _format_elapsed

    assert _format_elapsed(0.0) == "0s"
    assert _format_elapsed(59.9) == "59s"
    assert _format_elapsed(60.0) == "1m 0s"
    assert _format_elapsed(190.6) == "3m 10s"


def test_exec_region_shows_canceled_outcome():
    frontend = TerminalFrontend(PolicySet())
    frontend._last_turn_elapsed = 5.0
    frontend._turn_outcome = "canceled"
    text = "".join(fragment for _style, fragment in frontend._exec_region())
    assert "✕" in text
    assert "canceled" in text
    assert "done" not in text


def test_exec_region_shows_stopped_outcome():
    frontend = TerminalFrontend(PolicySet())
    frontend._last_turn_elapsed = 5.0
    frontend._turn_outcome = "stopped"
    text = "".join(fragment for _style, fragment in frontend._exec_region())
    assert "✕" in text
    assert "stopped" in text


def test_command_turn_records_no_done_indicator():
    # A turn that begins but never runs a graph (a REPL command) shows no done.
    frontend = TerminalFrontend(PolicySet())
    frontend._begin_turn()  # ticker no-ops without a running loop
    frontend._end_turn()
    assert frontend._last_turn_elapsed is None
    assert frontend._exec_region() == []


def test_executed_turn_records_done_indicator():
    frontend = TerminalFrontend(PolicySet())
    frontend._begin_turn()
    frontend.reset_event_stream()  # marks a real graph execution
    frontend._end_turn()
    assert frontend._last_turn_elapsed is not None
    text = "".join(fragment for _style, fragment in frontend._exec_region())
    assert "done" in text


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


def test_bottom_toolbar_has_no_execution_status_when_idle():
    frontend = TerminalFrontend(PolicySet())
    v2_display.reset_display()
    text = "".join(fragment for _style, fragment in frontend._bottom_toolbar())
    assert "Esc stop" not in text
    assert "non-trust" in text


@pytest.mark.asyncio
async def test_wait_for_stop_signal_without_controller_blocks():
    frontend = TerminalFrontend(PolicySet())
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(frontend.wait_for_stop_signal(), timeout=0.05)


@pytest.mark.asyncio
async def test_turn_tick_flushes_deferred_markdown_before_invalidating(monkeypatch):
    frontend = TerminalFrontend(PolicySet())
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
    frontend = TerminalFrontend(PolicySet())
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


async def _run_one_tick(frontend: TerminalFrontend) -> None:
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
    monkeypatch.setattr("austere.tui.frontend.sys.stdin", _TtyStdin())
    frontend = TerminalFrontend(PolicySet())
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
    monkeypatch.setattr("austere.tui.frontend.sys.stdin", _TtyStdin())
    frontend = TerminalFrontend(PolicySet())
    frontend._controller = _controller()
    frontend._controller.stop_event.set()  # stale idle Esc
    frontend._begin_turn()  # clears it
    try:
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(frontend.wait_for_stop_signal(), timeout=0.05)
    finally:
        frontend._end_turn()
