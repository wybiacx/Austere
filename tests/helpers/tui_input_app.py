from __future__ import annotations

import asyncio

from prompt_toolkit.application.current import create_app_session
from prompt_toolkit.input import DummyInput
from prompt_toolkit.output import DummyOutput

from austere.tui import input_app as input_app_module
from austere.tui.clipboard import ClipboardContent
from austere.tui.input_app import ReplInputController


def _controller(notify=None, status_row=None, nav_chips=None) -> ReplInputController:
    with create_app_session(input=DummyInput(), output=DummyOutput()):
        return ReplInputController(
            status_row=status_row or (lambda: []),
            exec_region=lambda: [],
            cycle_approval_mode=lambda: None,
            notify=notify,
            nav_chips=nav_chips,
        )


class _ChipNavController:
    """Stand-in for the prompt with a given background chip focus/expansion.

    Which groups are on screen is keyboard state owned by the controller, so an
    adapter built without one renders no panel at all. Tests that only care
    about what a panel looks like install this instead of driving a real
    prompt_toolkit Application.
    """

    def __init__(self, focused: str | None = None, *expanded: str) -> None:
        self.focused = focused
        self.expanded = frozenset(expanded)
        # Turn boundaries clear stale idle Esc through the controller.
        self.stop_event = asyncio.Event()
        self.invalidated = 0

    def chip_nav_state(self) -> tuple[str | None, frozenset[str]]:
        return self.focused, self.expanded

    def invalidate(self) -> None:
        self.invalidated += 1


def _expand_chip(frontend, *chips: str) -> _ChipNavController:
    controller = _ChipNavController(chips[0] if chips else None, *chips)
    frontend._controller = controller
    return controller


def _patch_clipboard(monkeypatch, content: ClipboardContent) -> None:
    monkeypatch.setattr(input_app_module, "read_clipboard", lambda: content)


def _bindings(controller: ReplInputController):
    return {binding.keys: binding for binding in controller._app.key_bindings.bindings}
