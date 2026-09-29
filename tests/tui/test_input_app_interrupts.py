from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from austere.core.tools.flow.policy import PolicySet
from austere.tui.adapter import TerminalAdapter
from austere.tui.clipboard import ClipboardContent
from austere.tui.controls import ReplInputController
from austere.tui.controls import input_app as input_app_module
from tests.helpers.tui_input_app import _bindings, _controller, _patch_clipboard


def test_signal_interrupt_keeps_active_set():
    # Regression: clearing _active here would freeze the prompt if the REPL
    # continues after KeyboardInterrupt instead of exiting.
    controller = _controller()
    assert controller._active.is_set()
    controller._signal_interrupt(KeyboardInterrupt())
    assert controller._active.is_set()
    assert controller._interrupt_pending is True


def _ctrl_c_event(exited: list[dict] | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        key_sequence=[SimpleNamespace(key="c-c")],
        app=SimpleNamespace(
            exit=lambda **kw: exited.append(kw) if exited is not None else None,
            invalidate=lambda: None,
        ),
    )


@pytest.mark.asyncio
async def test_first_ctrl_c_clears_line_and_arms_exit_confirmation():
    controller = _controller()
    controller._buffer.text = "half typed"
    exited: list[dict] = []

    _bindings(controller)[("c-c",)].handler(_ctrl_c_event(exited))

    assert controller._buffer.text == ""  # still bash-like: the line is cleared
    assert controller._interrupt_pending is False  # but the REPL is NOT left
    assert not exited  # the app keeps running; the prompt does not blink
    assert controller._exit_confirm_active is True
    # The confirmation takes the status row over instead of adding a line.
    text = "".join(fragment for _style, fragment in controller._status_fragments())
    assert "press ctrl+c again to exit" in text


@pytest.mark.asyncio
async def test_second_ctrl_c_signals_interrupt_and_restores_status_row():
    controller = _controller(status_row=lambda: [("", "manual")])
    binding = _bindings(controller)[("c-c",)]
    exited: list[dict] = []

    binding.handler(_ctrl_c_event(exited))
    binding.handler(_ctrl_c_event(exited))

    assert controller._interrupt_pending is True
    assert isinstance(controller._interrupt, KeyboardInterrupt)
    assert controller._active.is_set()  # not frozen
    assert not exited  # EOF reaches the REPL without cycling the alternate screen
    assert controller._exit_confirm_active is False
    assert controller._status_fragments() == [("", "manual")]


@pytest.mark.asyncio
async def test_typing_disarms_the_exit_confirmation():
    controller = _controller(status_row=lambda: [("", "manual")])
    binding = _bindings(controller)[("c-c",)]
    binding.handler(_ctrl_c_event())
    assert controller._exit_confirm_active is True

    controller._buffer.insert_text("still here")

    assert controller._exit_confirm_active is False
    assert controller._status_fragments() == [("", "manual")]
    # The next Ctrl+C is a first press again: it must not exit.
    exited: list[dict] = []
    binding.handler(_ctrl_c_event(exited))
    assert controller._interrupt_pending is False
    assert not exited


@pytest.mark.asyncio
async def test_exit_confirmation_expires_after_the_timeout(monkeypatch):
    monkeypatch.setattr(input_app_module, "EXIT_CONFIRM_TIMEOUT", 0.01)
    controller = _controller(status_row=lambda: [("", "manual")])
    binding = _bindings(controller)[("c-c",)]
    binding.handler(_ctrl_c_event())
    assert controller._exit_confirm_active is True

    await asyncio.sleep(0.05)

    assert controller._exit_confirm_active is False
    assert controller._status_fragments() == [("", "manual")]
    # Expired means expired: the next press only re-arms.
    exited: list[dict] = []
    binding.handler(_ctrl_c_event(exited))
    assert controller._interrupt_pending is False
    assert not exited


@pytest.mark.asyncio
async def test_escape_only_cancels_the_exit_confirmation():
    # Esc is the cancel key: while the confirmation is armed it must not also
    # retract a queued line or request a stop.
    controller = _controller()
    controller._submit("queued work")
    _bindings(controller)[("c-c",)].handler(_ctrl_c_event())
    assert controller._exit_confirm_active is True

    _bindings(controller)[("escape",)].handler(
        SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None, is_running=False))
    )

    assert controller._exit_confirm_active is False
    assert controller.pending() == ["queued work"]  # nothing retracted
    assert not controller.stop_event.is_set()  # no stop requested


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [("c-l",), ("escape",), ("s-tab",)])
async def test_other_keys_disarm_the_exit_confirmation(key):
    # Any deliberate keystroke says "I'm still here" — not just typed text, so
    # clearing the input or hitting Esc must not leave the exit press armed.
    controller = _controller()
    ctrl_c = _bindings(controller)[("c-c",)]
    ctrl_c.handler(_ctrl_c_event())
    assert controller._exit_confirm_active is True

    _bindings(controller)[key].handler(SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None, is_running=False)))

    assert controller._exit_confirm_active is False
    exited: list[dict] = []
    ctrl_c.handler(_ctrl_c_event(exited))
    assert controller._interrupt_pending is False  # a first press again
    assert not exited


@pytest.mark.asyncio
async def test_failed_paste_still_disarms_the_exit_confirmation(monkeypatch):
    # A paste that inserts nothing never reaches on_text_changed, so the key
    # handler itself has to disarm.
    controller = _controller()
    _patch_clipboard(monkeypatch, ClipboardContent(kind="empty"))
    _bindings(controller)[("c-c",)].handler(_ctrl_c_event())

    await _bindings(controller)[("c-v",)].handler(SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None)))

    assert controller._buffer.text == ""  # nothing pasted
    assert controller._exit_confirm_active is False


def test_idle_ctrl_d_still_exits_on_the_first_press():
    # The two-press rule is Ctrl+C only; Ctrl+D keeps bash EOF semantics.
    controller = _controller()
    exited: list[dict] = []
    _bindings(controller)[("c-d",)].handler(
        SimpleNamespace(
            key_sequence=[SimpleNamespace(key="c-d")],
            app=SimpleNamespace(exit=lambda **kw: exited.append(kw), invalidate=lambda: None),
        )
    )
    assert controller._interrupt_pending is True
    assert isinstance(controller._interrupt, EOFError)
    assert not exited  # Only controller.stop() releases the terminal.


@pytest.mark.asyncio
async def test_ctrl_c_during_turn_requests_stop_instead_of_interrupt():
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

    # Idle again: Ctrl+C falls back to the two-press interrupt path.
    turn_active["value"] = False
    exited: list[dict] = []
    binding.handler(_ctrl_c_event(exited))
    binding.handler(_ctrl_c_event(exited))
    assert controller._interrupt_pending is True
    assert isinstance(controller._interrupt, KeyboardInterrupt)
    assert not exited  # Only controller.stop() releases the terminal.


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
    assert not exited  # Only controller.stop() releases the terminal.


@pytest.mark.asyncio
async def test_wait_for_stop_signal_without_controller_blocks():
    frontend = TerminalAdapter(PolicySet())
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(frontend.wait_for_stop_signal(), timeout=0.05)
