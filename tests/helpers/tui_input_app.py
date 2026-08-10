from __future__ import annotations

from prompt_toolkit.application.current import create_app_session
from prompt_toolkit.input import DummyInput
from prompt_toolkit.output import DummyOutput

from austere.tui import input_app as input_app_module
from austere.tui.clipboard import ClipboardContent
from austere.tui.input_app import ReplInputController


def _controller(notify=None, status_row=None) -> ReplInputController:
    with create_app_session(input=DummyInput(), output=DummyOutput()):
        return ReplInputController(
            status_row=status_row or (lambda: []),
            exec_region=lambda: [],
            cycle_approval_mode=lambda: None,
            notify=notify,
        )


def _patch_clipboard(monkeypatch, content: ClipboardContent) -> None:
    monkeypatch.setattr(input_app_module, "read_clipboard", lambda: content)


def _bindings(controller: ReplInputController):
    return {binding.keys: binding for binding in controller._app.key_bindings.bindings}
