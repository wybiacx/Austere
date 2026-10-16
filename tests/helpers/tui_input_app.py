from __future__ import annotations

import asyncio
from types import SimpleNamespace

from prompt_toolkit.application.current import create_app_session
from prompt_toolkit.input import DummyInput
from prompt_toolkit.output import DummyOutput

from austere.tui.clipboard import ClipboardContent
from austere.tui.controls import PanelNavState, ReplInputController
from austere.tui.controls import input_app as input_app_module


def _controller(
    notify=None,
    status_row=None,
    nav_chips=None,
    panel_task_ids=None,
    request_kill=None,
    exec_region=None,
    transcript=None,
    background_panel=None,
    open_task_detail=None,
) -> ReplInputController:
    with create_app_session(input=DummyInput(), output=DummyOutput()):
        return ReplInputController(
            status_row=status_row or (lambda: []),
            exec_region=exec_region or (lambda: []),
            cycle_approval_mode=lambda: None,
            notify=notify,
            nav_chips=nav_chips,
            panel_task_ids=panel_task_ids,
            request_kill=request_kill,
            background_panel=background_panel,
            open_task_detail=open_task_detail,
            transcript=transcript,
        )


class _ChipNavController:
    """Stand-in for the prompt with a given panel-navigation state.

    Which group is open (and which row is selected) is keyboard state owned by
    the controller, so an adapter built without one renders no panel at all.
    Tests that only care about what a panel looks like install this instead of
    driving a real prompt_toolkit Application.
    """

    def __init__(
        self,
        focused: str | None = None,
        expanded: str | None = None,
        selected: int = 0,
        confirm: str | None = None,
        detail: str | None = None,
    ) -> None:
        self.state = PanelNavState(
            focused_chip=focused,
            expanded_chip=expanded,
            selected_index=selected,
            kill_confirm_task_id=confirm,
            detail_task_id=detail,
        )
        # Turn boundaries clear stale idle Esc through the controller.
        self.stop_event = asyncio.Event()
        self.invalidated = 0

    def panel_state(self) -> PanelNavState:
        return self.state

    def invalidate(self) -> None:
        self.invalidated += 1


def _expand_chip(
    frontend, chip: str | None = None, *, selected: int = 0, confirm: str | None = None
) -> _ChipNavController:
    controller = _ChipNavController(chip, chip, selected, confirm)
    frontend._controller = controller
    return controller


def _patch_clipboard(monkeypatch, content: ClipboardContent) -> None:
    monkeypatch.setattr(input_app_module, "read_clipboard", lambda: content)


def _bindings(controller: ReplInputController):
    """Last binding per key tuple — only safe for keys with a single binding."""
    return {binding.keys: binding for binding in controller._app.key_bindings.bindings}


def _active(controller: ReplInputController, *keys: str):
    """The bindings for `keys` whose filter currently passes."""
    return [b for b in controller._app.key_bindings.bindings if tuple(b.keys) == keys and b.filter()]


def _press(controller: ReplInputController, *keys: str, event=None) -> None:
    """Dispatch like prompt_toolkit does: same-key bindings are told apart by
    their filters (chip layer vs modal panel layer), last active match wins."""
    matches = _active(controller, *keys)
    assert matches, f"no active binding for {keys}"
    matches[-1].handler(event or _simple_event(keys[-1]))


def _simple_event(key: str = "x"):
    return SimpleNamespace(
        app=SimpleNamespace(invalidate=lambda: None, exit=lambda **kwargs: None),
        arg=1,
        key_sequence=[SimpleNamespace(key=key)],
    )
