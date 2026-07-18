"""ReplInputController — the single persistent prompt_toolkit input owner.

The whole TTY session keeps ONE Application alive so the input box stays visible
while the agent executes. Agent output is printed above it via `patch_stdout()`
(entered by `TerminalAdapter.interactive_session`).

Layout (pinned at the bottom, output scrolls above it)::

    <spinner / streaming tool-output tail>   ← live region, only while executing
    ──────────────────────────────────────   ← top rule
    › the user's input                        ← editable buffer
    ──────────────────────────────────────   ← bottom rule
    manual   deepseek-v4-pro · max   ctx ▰▱▱ 12%   ← persistent status row

Lifecycle
=========
- The Application runs persistently; the Enter `accept_handler` pushes the line
  onto `submissions` and clears the buffer WITHOUT exiting, so the prompt never
  disappears. `read_prompt()` drains that queue (lines typed during execution
  simply queue for the next turn — type-ahead).
- `stop_event` is set by Esc; `wait_for_stop_signal()` awaits it.
- Modal dialogs cannot run a second Application concurrently, so `pause()` exits
  the app (the Buffer keeps its text) and `resume()` re-runs it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import suppress

from prompt_toolkit.application import Application
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import AnyFormattedText
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import Layout
from prompt_toolkit.layout.containers import ConditionalContainer, Float, FloatContainer, HSplit, Window
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.layout.menus import CompletionsMenu

from austere.tui.prompt import PROMPT_STYLE, V2CommandCompleter, create_input_history
from austere.tui.theme import GLYPHS


class _PauseSignal(BaseException):
    """Raised via app.exit() to suspend the app while a modal Application runs."""


class ReplInputController:
    """Owns the persistent input box; maps read_prompt/wait_for_stop onto it."""

    def __init__(
        self,
        *,
        status_row: Callable[[], AnyFormattedText],
        exec_region: Callable[[], AnyFormattedText],
        cycle_approval_mode: Callable[[], object],
        is_turn_active: Callable[[], bool] | None = None,
    ) -> None:
        # Pending type-ahead lines awaiting the next turn. A plain list (not a
        # Queue) so the box can display them and Esc can retract the last one.
        self._pending: list[str] = []
        self._item_event = asyncio.Event()
        self._interrupt_pending = False
        self.stop_event = asyncio.Event()
        self._status_row = status_row
        self._exec_region = exec_region
        self._cycle_approval_mode = cycle_approval_mode
        self._is_turn_active = is_turn_active
        self._buffer = Buffer(
            multiline=False,
            completer=V2CommandCompleter(),
            complete_while_typing=True,
            history=create_input_history(),
            auto_suggest=AutoSuggestFromHistory(),
            accept_handler=self._accept,
        )
        self._app: Application = self._build_app()
        self._loop_task: asyncio.Task[None] | None = None
        self._active = asyncio.Event()
        self._active.set()
        self._interrupt: BaseException | None = None
        self._closed = False

    # ── lifecycle ────────────────────────────────────────────────────────────

    def start(self) -> None:
        if self.running:
            return
        self._closed = False
        self._active.set()
        self._loop_task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        """Fully tear down the app + loop (used at shutdown and around modals).

        Awaiting the loop task guarantees prompt_toolkit has restored the
        terminal and detached stdin before the caller runs a modal Application,
        so there is never a second reader competing for input.
        """
        self._closed = True
        self._active.set()
        self._exit_app()
        if self._loop_task is not None:
            with suppress(asyncio.CancelledError):
                await self._loop_task
        self._loop_task = None

    def _exit_app(self) -> None:
        if self._app.is_running:
            try:
                self._app.exit(exception=_PauseSignal())
            except Exception:
                # Already exiting (e.g. a key handler set the result first).
                pass

    @property
    def running(self) -> bool:
        return self._loop_task is not None and not self._loop_task.done()

    # ── PromptIO bridge ──────────────────────────────────────────────────────

    async def next_submission(self) -> str:
        while True:
            if self._interrupt_pending:
                self._interrupt_pending = False
                exc = self._interrupt or EOFError()
                self._interrupt = None
                raise exc
            if self._pending:
                text = self._pending.pop(0)
                if not self._pending:
                    self._item_event.clear()
                self.invalidate()
                return text
            self._item_event.clear()
            await self._item_event.wait()

    def invalidate(self) -> None:
        if self._app.is_running:
            self._app.invalidate()

    def request_urgent_redraw(self, app: Application | object | None = None) -> None:
        """Best-effort immediate redraw for latency-sensitive prompt changes.

        Esc retracting a queued pending line should be visible even while agent
        output is busy. Direct redraw is only attempted when prompt_toolkit is
        not in its temporary terminal-output section; otherwise, fall back to
        the normal coalesced invalidate path.
        """
        app = app or self._app
        invalidate = getattr(app, "invalidate", None)
        if not getattr(app, "is_running", False) or getattr(app, "_running_in_terminal", False):
            if callable(invalidate):
                invalidate()
            return
        redraw = getattr(app, "_redraw", None)
        if callable(redraw):
            try:
                redraw()
                return
            except Exception:
                pass
        if callable(invalidate):
            invalidate()

    def _submit(self, text: str) -> None:
        self._pending.append(text)
        self._item_event.set()
        self.invalidate()

    def _signal_interrupt(self, exc: BaseException) -> None:
        # Do NOT clear _active: the run loop must be free to re-run the app so the
        # prompt stays alive. next_submission() raises the interrupt; whether the
        # REPL exits or keeps going, the prompt never freezes.
        self._interrupt = exc
        self._interrupt_pending = True
        self._item_event.set()

    def pending(self) -> list[str]:
        return list(self._pending)

    # ── internals ────────────────────────────────────────────────────────────

    async def _run_loop(self) -> None:
        while not self._closed:
            await self._active.wait()
            if self._closed:
                break
            try:
                await self._app.run_async()
            except _PauseSignal:
                continue
            except (EOFError, KeyboardInterrupt) as exc:
                self._signal_interrupt(exc)
            except asyncio.CancelledError:
                break

    def _accept(self, buff: Buffer) -> bool:
        # Ignore empty / whitespace-only input: Enter on a blank box is a no-op.
        if buff.text.strip():
            self._submit(buff.text)
        return False  # clear the buffer after accepting

    def _pending_fragments(self):
        fragments: list[tuple[str, str]] = []
        for index, item in enumerate(self._pending):
            if index:
                fragments.append(("", "\n"))
            fragments.append(("", "  "))
            fragments.append(("class:pending.marker", "> "))
            fragments.append(("class:pending", item))
        return fragments

    def _line_prefix(self, line_number: int, wrap_count: int):
        # "› " on the first visual line; continuation lines (explicit newlines
        # via Ctrl-J or soft-wrapped long input) align under it with 2 spaces.
        if line_number == 0 and wrap_count == 0:
            return [("class:prompt", f"{GLYPHS['prompt_prefix']} ")]
        return [("", "  ")]

    def _build_app(self) -> Application:
        input_window = Window(
            BufferControl(buffer=self._buffer),
            get_line_prefix=self._line_prefix,
            wrap_lines=True,
            dont_extend_height=True,
            height=Dimension(min=1),
        )
        exec_visible = Condition(lambda: bool(self._exec_region()))
        exec_window = ConditionalContainer(
            Window(
                FormattedTextControl(self._exec_region),
                dont_extend_height=True,
                style="class:bottom-toolbar",
            ),
            filter=exec_visible,
        )
        # One blank line between the spinner/exec region and the input box.
        exec_spacer = ConditionalContainer(Window(height=1), filter=exec_visible)
        pending_window = ConditionalContainer(
            Window(
                FormattedTextControl(self._pending_fragments),
                dont_extend_height=True,
                style="class:bottom-toolbar",
            ),
            filter=Condition(lambda: bool(self._pending)),
        )
        rule = Window(height=1, char=GLYPHS["section_rule"], style="class:rule")
        status_window = Window(
            FormattedTextControl(self._status_row),
            height=1,
            style="class:bottom-toolbar",
        )
        # Status row sits just below the input box, then one blank line.
        bottom_spacer = Window(height=1)
        body = HSplit(
            [
                exec_window,
                exec_spacer,
                pending_window,
                rule,
                input_window,
                rule,
                status_window,
                bottom_spacer,
            ]
        )
        root = FloatContainer(
            content=body,
            floats=[Float(xcursor=True, ycursor=True, content=CompletionsMenu(max_height=8, scroll_offset=1))],
        )
        app = Application(
            layout=Layout(root, focused_element=input_window),
            key_bindings=self._build_keys(),
            style=PROMPT_STYLE,
            full_screen=False,
            erase_when_done=True,
        )
        # Shorten the escape-sequence timeout so a lone Esc (stop / retract a
        # pending line) registers promptly instead of after the 0.5s default.
        # Arrow-key escape sequences still parse: they arrive batched in one read.
        app.ttimeoutlen = 0.05
        return app

    def _build_keys(self) -> KeyBindings:
        kb = KeyBindings()

        @kb.add("s-tab")
        def _toggle(event):
            self._cycle_approval_mode()
            event.app.invalidate()

        @kb.add("c-l")
        def _clear_input(event):
            self._buffer.reset()
            event.app.invalidate()

        @kb.add("c-j")
        def _insert_newline(event):
            self._buffer.insert_text("\n")

        @kb.add("escape")
        def _stop(event):
            # Esc retracts the most recent queued type-ahead line if any; only
            # once the queue is empty does Esc request a stop of the current turn.
            if self._pending:
                self._pending.pop()
                if not self._pending:
                    self._item_event.clear()
                self.request_urgent_redraw(event.app)
            else:
                self.stop_event.set()
                event.app.invalidate()

        @kb.add("c-c")
        @kb.add("c-d")
        def _interrupt(event):
            key = event.key_sequence[-1].key
            if key == "c-c" and self._is_turn_active is not None and self._is_turn_active():
                # While a turn is executing, Ctrl+C means "stop the turn" (same
                # as Esc) — muscle memory from other CLIs. It never retracts
                # queued type-ahead and keeps any half-typed input intact.
                self.stop_event.set()
                event.app.invalidate()
                return
            exc = EOFError() if key == "c-d" else KeyboardInterrupt()
            self._signal_interrupt(exc)
            self._buffer.reset()  # clear the half-typed line (bash-like Ctrl-C)
            # Exit this app run; the loop re-runs it (a fresh prompt) because
            # _active stays set, so the prompt survives even if the REPL continues.
            event.app.exit(exception=_PauseSignal())

        return kb
