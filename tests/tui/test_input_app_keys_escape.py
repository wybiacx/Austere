from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from austere.core.tools.flow.policy import PolicySet
from austere.tui.adapter import TerminalAdapter
from tests.helpers.tui_input_app import _bindings, _controller


def test_controller_binds_expected_keys():
    keys = _bindings(_controller())
    assert ("c-l",) in keys
    assert ("c-j",) in keys
    assert ("c-v",) in keys
    assert ("escape", "v") in keys
    assert ("escape",) in keys
    # Double-Esc rollback is back, now gated: it only reinterprets the idle case
    # (empty queue, no running turn), so retracting pending lines cannot misfire.
    assert ("escape", "escape") in keys


def test_escape_key_timeouts_are_both_shortened():
    # A lone Esc waits on ttimeoutlen (parser) AND timeoutlen (the ("escape","v")
    # prefix). Leaving timeoutlen at its 1.0s default made Esc register ~1s late;
    # dropping it to 0.05s was too tight for Alt+V on a real terminal.
    app = _controller()._app
    assert app.ttimeoutlen == 0.05
    assert app.timeoutlen == 0.1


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


def test_double_escape_queues_rollback_when_idle():
    controller = _controller()
    binding = _bindings(controller)[("escape", "escape")]

    binding.handler(SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None)))

    assert controller.pending() == ["/rollback"]
    assert not controller.stop_event.is_set()


def test_double_escape_retracts_two_queued_lines_instead_of_rolling_back():
    controller = _controller()
    for text in ("first", "second", "third"):
        controller._submit(text)
    binding = _bindings(controller)[("escape", "escape")]

    binding.handler(SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None)))

    assert controller.pending() == ["first"]  # exactly two single-Esc presses
    assert not controller.stop_event.is_set()


def test_double_escape_stops_the_turn_instead_of_rolling_back():
    controller = _controller()
    controller._is_turn_active = lambda: True
    binding = _bindings(controller)[("escape", "escape")]

    binding.handler(SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None)))

    assert controller.stop_event.is_set()
    assert controller.pending() == []


@pytest.mark.asyncio
async def test_double_escape_only_cancels_the_exit_confirmation():
    controller = _controller()
    controller._arm_exit_confirm()
    binding = _bindings(controller)[("escape", "escape")]

    binding.handler(SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None)))

    assert controller._exit_confirm_active is False
    assert controller.pending() == []
    assert not controller.stop_event.is_set()


class _TtyStdin:
    def isatty(self) -> bool:
        return True


@pytest.mark.asyncio
async def test_esc_after_begin_turn_is_honored(monkeypatch):
    # An Esc landing between _begin_turn() and wait_for_stop_signal() must stop.
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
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
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    frontend = TerminalAdapter(PolicySet())
    frontend._controller = _controller()
    frontend._controller.stop_event.set()  # stale idle Esc
    frontend._begin_turn()  # clears it
    try:
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(frontend.wait_for_stop_signal(), timeout=0.05)
    finally:
        frontend._end_turn()
