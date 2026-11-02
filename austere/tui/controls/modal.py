"""Dialogs embedded in the REPL's sole Application and input reader."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from prompt_toolkit.application import Application
from prompt_toolkit.application.current import set_app
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import Layout
from prompt_toolkit.layout.containers import Container, DynamicContainer, HSplit, Window
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl, UIControl
from prompt_toolkit.layout.dimension import Dimension

from austere.tui.controls.frame import framed as framed_container
from austere.tui.controls.style import PROMPT_STYLE, PROMPT_STYLE_TRANSFORMATION, prompt_color_depth
from austere.tui.theme import GLYPHS

ModalPresentation = Literal["docked", "fullscreen", "auto"]


def docked_modal_height(rows: int) -> int:
    available = max(1, rows)
    return max(1, min(available - 1, max(6, available // 2)))


class _ModalContainer(HSplit):
    def __init__(self, host: ModalHost) -> None:
        super().__init__([DynamicContainer(host.container)])
        self.host = host

    def preferred_height(self, width: int, max_available_height: int) -> Dimension:
        natural = super().preferred_height(width, max_available_height)
        presentation = self.host.panel.presentation if self.host.panel is not None else "docked"
        if presentation == "fullscreen":
            return Dimension(preferred=natural.preferred)
        limit = max_available_height if presentation == "auto" else docked_modal_height(max_available_height)
        height = min(natural.preferred, limit)
        return Dimension(max=height, preferred=height)


@dataclass
class ModalPanel:
    container: Container
    focus: UIControl
    key_bindings: KeyBindings
    on_result: Callable[[Any], None] | None = None
    on_close: Callable[[], None] | None = None
    presentation: ModalPresentation = "docked"

    def complete(self, event, result: Any) -> None:
        if self.on_result is not None:
            self.on_result(result)
        else:
            event.app.exit(result=result)

    def standalone(self, *, input=None, output=None, erase_when_done=True) -> Application:
        """Small harness for isolated controls; the REPL never runs this."""
        app = Application(
            layout=Layout(self.container, focused_element=self.focus),
            key_bindings=self.key_bindings,
            style=PROMPT_STYLE,
            style_transformation=PROMPT_STYLE_TRANSFORMATION,
            color_depth=prompt_color_depth,
            full_screen=False,
            erase_when_done=erase_when_done,
            input=input,
            output=output,
        )
        app.ttimeoutlen = 0.05
        app.timeoutlen = 0.1
        return app


class ModalHost:
    def __init__(self) -> None:
        self.panel: ModalPanel | None = None
        self.future: asyncio.Future | None = None
        self.empty = Window()
        self.empty_keys = KeyBindings()
        self._app: Application | None = None
        self.display = _ModalContainer(self)

    @property
    def fullscreen(self) -> bool:
        panel = self.panel
        if panel is None:
            return False
        if panel.presentation == "auto" and self._app is not None:
            size = self._app.output.get_size()
            with set_app(self._app):
                height = panel.container.preferred_height(size.columns, size.rows).preferred
            return height >= size.rows
        return panel.presentation == "fullscreen"

    @property
    def active(self) -> bool:
        return self.panel is not None

    def container(self) -> Container:
        return self.panel.container if self.panel is not None else self.empty

    def key_bindings(self) -> KeyBindings:
        return self.panel.key_bindings if self.panel is not None else self.empty_keys

    async def show(self, app: Application, panel: ModalPanel):
        if self.active:
            raise RuntimeError("a modal interaction is already active")
        future = asyncio.get_running_loop().create_future()
        previous_focus = app.layout.current_control
        self.panel, self.future = panel, future
        self._app = app

        def finish(result) -> None:
            if not future.done():
                future.set_result(result)

        panel.on_result = finish
        app.layout.focus(panel.focus)
        app.invalidate()
        try:
            return await future
        finally:
            if panel.on_close is not None:
                panel.on_close()
            panel.on_result = None
            self.panel, self.future = None, None
            self._app = None
            app.layout.focus(previous_focus)
            app.invalidate()

    def cancel(self) -> None:
        if self.future is not None and not self.future.done():
            self.future.cancel()


def input_panel(label: str, *, allow_rollback_shortcut: bool, framed: bool = False, hint: str = "") -> ModalPanel:
    """A one-shot labelled text prompt (plan feedback and the like).

    `framed` puts it in the docked-panel frame (D47): the label becomes the
    frame title, the input row gets the prompt glyph, and `hint` sits on the
    bottom border. Unframed it keeps the label row above the input.
    """
    keys = KeyBindings()
    buffer = Buffer(multiline=False, accept_handler=lambda _buffer: True)
    control = BufferControl(buffer=buffer)
    if framed:

        def prefix(line_number: int, wrap_count: int):
            if line_number == 0 and wrap_count == 0:
                return [("class:prompt", f"{GLYPHS['prompt_prefix']} ")]
            return [("", "  ")]

        container = framed_container(
            Window(control, wrap_lines=True, get_line_prefix=prefix, height=Dimension(min=1), dont_extend_height=True),
            title=label.strip(),
            legend=[hint] if hint else [],
        )
    else:
        container = HSplit(
            [
                Window(FormattedTextControl(label), dont_extend_height=True, wrap_lines=True),
                Window(control, wrap_lines=True, height=Dimension(min=1), dont_extend_height=True),
            ]
        )
    panel = ModalPanel(container, control, keys)

    @keys.add("enter")
    def accept(event):
        panel.complete(event, buffer.text)

    @keys.add("escape")
    @keys.add("c-c")
    @keys.add("c-d")
    def cancel(event):
        panel.complete(event, None)

    @keys.add("c-j")
    def newline(event):
        buffer.insert_text("\n")

    @keys.add("c-l")
    def clear(event):
        buffer.reset()

    if allow_rollback_shortcut:

        @keys.add("escape", "escape")
        def rollback(event):
            panel.complete(event, "/rollback")

    return panel
