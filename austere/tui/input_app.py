"""ReplInputController — the single persistent prompt_toolkit input owner.

The whole TTY session keeps ONE Application alive so the input box stays visible
while the agent executes. Agent output is printed above it via `patch_stdout()`
(entered by `TerminalAdapter.interactive_session`).

Layout (pinned at the bottom, output scrolls above it)::

    <spinner / streaming tool-output tail>   ← live region, only while executing
    ──────────────────────────────────────   ← top rule
    › the user's input                        ← editable buffer
    ──────────────────────────────────────   ← bottom rule
    manual   deepseek-v4-pro · max      ━━──────── 18%   ← persistent status row

While a background-task panel is expanded (Enter on a focused status-row
chip) the rules and input box hide and the panel is modal: ↓/↑ select a task,
←/→ switch groups, `x` twice kills, Esc/Enter closes — one function at a time.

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
from dataclasses import dataclass

from prompt_toolkit.application import Application
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.filters import Condition, has_selection
from prompt_toolkit.formatted_text import AnyFormattedText
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import Layout
from prompt_toolkit.layout.containers import ConditionalContainer, Float, FloatContainer, HSplit, Window
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.layout.menus import CompletionsMenu

from austere.app.attachments import AttachmentSpec, PromptSubmission, validate_attachment_spec
from austere.core.llm.attachment_limits import MAX_IMAGE_ATTACHMENT_BYTES
from austere.tui.clipboard import EMPTY_CLIPBOARD_HINT, read_clipboard
from austere.tui.controls import PROMPT_STYLE
from austere.tui.layout import count_phrase
from austere.tui.prompt import V2CommandCompleter, create_input_history
from austere.tui.theme import GLYPHS

# Idle Ctrl+C is a two-step exit: the first press clears the line and arms this
# confirmation, which takes the status row over; the second press interrupts for
# real. Text edits (through the buffer hook) and every key handler registered
# below disarm it, so a stray Ctrl+C never leaves the REPL. Navigation-only
# default bindings (arrows, Home/End, Tab) do not — on the line Ctrl+C just
# cleared they do nothing anyway, and the timeout is the backstop.
EXIT_CONFIRM_HINT = "press Ctrl+C again to exit"
EXIT_CONFIRM_TIMEOUT = 2.0

# Kill confirmation inside an open task panel: the first `x` arms it on the
# selected task, the second executes. Anything else — moving the selection,
# Esc, switching groups, or this timeout — takes it back.
KILL_CONFIRM_TIMEOUT = 2.0


@dataclass(frozen=True)
class PanelNavState:
    """Snapshot of the chip/panel navigation state, reconciled on read."""

    focused_chip: str | None
    expanded_chip: str | None
    selected_index: int
    kill_confirm_task_id: str | None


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
        notify: Callable[[str, bool], None] | None = None,
        nav_chips: Callable[[], tuple[str, ...]] | None = None,
        panel_task_ids: Callable[[str], tuple[str, ...]] | None = None,
        request_kill: Callable[[str, str], None] | None = None,
    ) -> None:
        # Pending type-ahead submissions awaiting the next turn. A plain list
        # (not a Queue) so the box can display them and Esc can retract the
        # last one. Each entry carries its own attachments — with type-ahead a
        # paste must bind to the message being typed, not "the next turn".
        self._pending: list[PromptSubmission] = []
        self._item_event = asyncio.Event()
        self._interrupt_pending = False
        self.stop_event = asyncio.Event()
        self._status_row = status_row
        self._exec_region = exec_region
        self._cycle_approval_mode = cycle_approval_mode
        self._is_turn_active = is_turn_active
        # Paste feedback channel (message, is_error); wired to the transcript
        # printers by the adapter, a no-op in tests/headless.
        self._notify = notify or (lambda message, error: None)
        # Draft attachments pasted into the buffer, keyed by their placeholder
        # token ("[image #N]"). The counter is session-monotonic so tokens from
        # different queued messages never collide.
        self._draft_attachments: dict[str, AttachmentSpec] = {}
        self._image_counter = 0
        # Buffer generation: bumped whenever the draft the user was composing
        # ends (submit, Ctrl+C reset, Ctrl+L clear). An async clipboard read
        # that finishes after the draft it was started in is discarded instead
        # of leaking its placeholder into the NEXT message's buffer.
        self._buffer_epoch = 0
        # Idle Ctrl+C exit confirmation (see EXIT_CONFIRM_HINT). Editing the
        # buffer is an explicit "I'm still here" and disarms it; Buffer.reset()
        # bypasses the text setter, so Ctrl+C clearing its own line does not.
        self._exit_confirm_active = False
        self._exit_confirm_timer: asyncio.TimerHandle | None = None
        # Status-row chip navigation. `nav_chips` reports the chips currently on
        # the row (keys, in display order); the focus below is a key into that
        # listing rather than an index, so a chip appearing or leaving while one
        # is focused shifts nothing under the user. No chips = no navigation.
        #
        # The expanded panel is MODAL: while a group is open the input box is
        # hidden (the layout filter reads _panel_open), the user drives the
        # panel alone, and exactly one group can be open at a time. Enter
        # opens/closes, ↓/↑ select a task row, ←/→ switch groups, `x` (pressed
        # twice) kills the selected task. The kill confirmation is keyed by
        # task_id, never by row index — tasks finish on their own clock and a
        # drifted list must re-arm instead of killing whatever slid under the
        # cursor. `panel_task_ids` maps a group key to its ordered task ids
        # (same source the panel renders from); `request_kill` fires the actual
        # kill (fire-and-forget — the panel never blocks on the outcome).
        self._nav_chips = nav_chips or (lambda: ())
        self._panel_task_ids = panel_task_ids or (lambda key: ())
        self._request_kill = request_kill or (lambda key, task_id: None)
        self._focused_chip: str | None = None
        self._expanded_chip: str | None = None
        self._panel_selected = 0
        self._kill_confirm: str | None = None
        self._kill_confirm_timer: asyncio.TimerHandle | None = None
        self._buffer = Buffer(
            multiline=False,
            completer=V2CommandCompleter(),
            complete_while_typing=True,
            history=create_input_history(),
            auto_suggest=AutoSuggestFromHistory(),
            accept_handler=self._accept,
            on_text_changed=lambda _buffer: self._on_text_changed(),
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

    async def next_submission(self) -> PromptSubmission:
        while True:
            if self._interrupt_pending:
                self._interrupt_pending = False
                exc = self._interrupt or EOFError()
                self._interrupt = None
                raise exc
            if self._pending:
                submission = self._pending.pop(0)
                if not self._pending:
                    self._item_event.clear()
                self.invalidate()
                return submission
            self._item_event.clear()
            await self._item_event.wait()

    def set_draft(self, text: str) -> None:
        """Replace the current draft (used to put a rolled-back input back).

        Overwriting ends whatever draft was there, so it follows the Ctrl+L
        bookkeeping: the epoch bump makes in-flight clipboard reads miss, and
        the abandoned draft's pasted images die with it.
        """
        self._buffer_epoch += 1
        self._draft_attachments.clear()
        self._buffer.text = text
        self._buffer.cursor_position = len(text)
        self.invalidate()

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

    def _submit(self, submission: PromptSubmission | str) -> None:
        if isinstance(submission, str):
            submission = PromptSubmission(text=submission)
        self._pending.append(submission)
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
        return [submission.text for submission in self._pending]

    # ── exit confirmation ────────────────────────────────────────────────────

    def _arm_exit_confirm(self) -> None:
        self._exit_confirm_active = True
        self._exit_confirm_timer = asyncio.get_running_loop().call_later(
            EXIT_CONFIRM_TIMEOUT, self._disarm_exit_confirm
        )
        self.invalidate()

    def _disarm_exit_confirm(self) -> None:
        if self._exit_confirm_timer is not None:
            self._exit_confirm_timer.cancel()
            self._exit_confirm_timer = None
        if self._exit_confirm_active:
            self._exit_confirm_active = False
            self.invalidate()

    def _on_text_changed(self) -> None:
        # Editing the buffer is an explicit "I'm back at the input": it disarms
        # the exit confirmation and drops status-row chip focus, so a keystroke
        # typed while a chip is focused lands in the buffer AND puts the cursor
        # back where the user is looking. A modal panel never sees this — its
        # swallow binding keeps keystrokes out of the hidden buffer.
        self._disarm_exit_confirm()
        self._blur_chip()

    # ── status-row chip / panel navigation ───────────────────────────────────

    def panel_state(self) -> PanelNavState:
        """The navigation snapshot, reconciled against the live chips and tasks.

        Background tasks finish on their own clock, so the chip the user
        focused, the group they opened, the row they selected, and the kill
        they armed can each go stale between two keystrokes. Reconciling on
        read (and clearing stale state in place) keeps focus off a vanished
        chip, closes the panel with its group (which also brings the input box
        back — the layout filter reads this state), clamps the selection to
        the shrunken list, and retracts a kill confirmation whose task is
        gone. The clear is idempotent bookkeeping, not state derived on the
        render path.
        """
        chips = set(self._nav_chips())
        if self._focused_chip is not None and self._focused_chip not in chips:
            self._focused_chip = None
        if self._expanded_chip is not None and self._expanded_chip not in chips:
            self._close_panel()
        if self._expanded_chip is not None:
            ids = self._panel_task_ids(self._expanded_chip)
            self._panel_selected = min(self._panel_selected, len(ids) - 1) if ids else 0
            if self._kill_confirm is not None and self._kill_confirm not in ids:
                self._disarm_kill_confirm()
        return PanelNavState(
            focused_chip=self._focused_chip,
            expanded_chip=self._expanded_chip,
            selected_index=self._panel_selected,
            kill_confirm_task_id=self._kill_confirm,
        )

    def _blur_chip(self) -> None:
        """Leave chip navigation. Deliberately does NOT close an open panel."""
        self._focused_chip = None

    def _chip_focused(self) -> bool:
        return self.panel_state().focused_chip is not None

    def _panel_open(self) -> bool:
        return self.panel_state().expanded_chip is not None

    def _close_panel(self) -> None:
        self._expanded_chip = None
        self._panel_selected = 0
        self._disarm_kill_confirm()

    def _arm_kill_confirm(self, task_id: str) -> None:
        self._disarm_kill_confirm()
        self._kill_confirm = task_id
        self._kill_confirm_timer = asyncio.get_running_loop().call_later(
            KILL_CONFIRM_TIMEOUT, self._disarm_kill_confirm
        )
        self.invalidate()

    def _disarm_kill_confirm(self) -> None:
        if self._kill_confirm_timer is not None:
            self._kill_confirm_timer.cancel()
            self._kill_confirm_timer = None
        if self._kill_confirm is not None:
            self._kill_confirm = None
            self.invalidate()

    # ── internals ────────────────────────────────────────────────────────────

    async def _paste_from_clipboard(self) -> None:
        """Ctrl+V: attach a clipboard image (or fall back to file / plain text).

        An image (bitmap, or an image file reference) becomes a draft
        attachment represented by an inline "[image #N]" placeholder; the spec
        binds to this message at accept time. Plain text pastes as text.
        """
        epoch = self._buffer_epoch
        content = await asyncio.to_thread(read_clipboard)
        if self._buffer_epoch != epoch:
            # The draft this paste was aimed at is gone (submitted or cleared
            # while the clipboard was being read); inserting now would bind the
            # content to the WRONG message. Drop it and ask for a re-paste.
            self._notify("clipboard paste discarded — input changed while reading; press Alt+V or Ctrl+V again", False)
            return
        if content.kind == "image":
            data = content.data or b""
            if not data:
                self._notify(EMPTY_CLIPBOARD_HINT, False)
                return
            if len(data) > MAX_IMAGE_ATTACHMENT_BYTES:
                self._notify(
                    f"clipboard image exceeds maximum size of {count_phrase(MAX_IMAGE_ATTACHMENT_BYTES, 'byte')}",
                    True,
                )
                return
            self._image_counter += 1
            spec = AttachmentSpec(
                data=data,
                kind="image",
                mime_type=content.mime_type or "image/png",
                name=f"clipboard-image-{self._image_counter}.png",
            )
            self._insert_attachment_placeholder(spec)
            return
        if content.kind == "file":
            try:
                spec = validate_attachment_spec(AttachmentSpec(path=content.path))
            except (FileNotFoundError, ValueError) as exc:
                self._notify(str(exc), True)
                return
            self._image_counter += 1
            self._insert_attachment_placeholder(spec)
            return
        if content.kind == "text":
            self._buffer.insert_text(content.text)
            return
        self._notify(EMPTY_CLIPBOARD_HINT, False)

    def _insert_attachment_placeholder(self, spec: AttachmentSpec) -> None:
        token = f"[image #{self._image_counter}]"
        self._draft_attachments[token] = spec
        self._buffer.insert_text(f"{token} ")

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
            self._buffer_epoch += 1  # this draft is done; in-flight pastes miss it
            self._submit(self._build_submission(buff.text))
        return False  # clear the buffer after accepting

    def _build_submission(self, text: str) -> PromptSubmission:
        """Bind draft attachments whose placeholder is still present in the text.

        Placeholders the user deleted mean "drop that attachment"; either way
        every draft is consumed here — the buffer is cleared after accept, so
        no token can survive into the next message.
        """
        found: list[tuple[int, AttachmentSpec]] = []
        for token, spec in self._draft_attachments.items():
            index = text.find(token)
            if index >= 0:
                found.append((index, spec))
        self._draft_attachments.clear()
        found.sort(key=lambda item: item[0])
        return PromptSubmission(text=text, attachments=tuple(spec for _index, spec in found))

    def _status_fragments(self):
        # The exit confirmation borrows the status row for its lifetime: one
        # row either way, so the box never jumps a line to announce itself.
        if self._exit_confirm_active:
            return [("", "  "), ("class:toolbar.hint", EXIT_CONFIRM_HINT)]
        return self._status_row()

    def _pending_fragments(self):
        fragments: list[tuple[str, str]] = []
        for index, item in enumerate(self._pending):
            if index:
                fragments.append(("", "\n"))
            fragments.append(("", "  "))
            fragments.append(("class:pending.marker", "> "))
            fragments.append(("class:pending", item.text))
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
        # The expanded task panel is modal: one function at a time, so the
        # whole input sandwich (rules included) yields its rows to the panel
        # and comes back the moment the panel closes — the filter reads the
        # same reconciled state the keys and renderers use, so a group
        # finishing its last task restores the box without a keystroke.
        input_section = ConditionalContainer(
            HSplit([rule, input_window, rule]),
            filter=Condition(lambda: not self._panel_open()),
        )
        status_window = Window(
            FormattedTextControl(self._status_fragments),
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
                input_section,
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
        # A lone Esc (stop / retract a pending line / cancel the exit
        # confirmation) has to clear two timers, and it is only prompt if BOTH
        # are shortened:
        #   ttimeoutlen — the vt100 parser can't tell "\x1b" apart from the head
        #     of an escape sequence (arrow keys are "\x1b[A") until this elapses.
        #   timeoutlen  — `escape` is both a complete binding and the prefix of
        #     every Alt+<key> binding, so the key processor waits this long for a
        #     possible second key. At the 1.0s default it, not ttimeoutlen,
        #     dominates: a lone Esc took ~1.05s to register.
        # timeoutlen is a direct trade, and its blast radius is wider than our
        # own Alt+V: it is the delivery window for ALL Esc-prefixed bindings,
        # including prompt_toolkit's 36 default emacs ones (Alt+B/F/D/Backspace
        # word motions, Alt+←/→, digit arguments). Batched bytes never need it,
        # but on a packet-splitting link (ssh/mosh) anything slower than this
        # degrades to "Esc + a literal character" — and an idle Esc retracts a
        # queued type-ahead line or requests a stop. 0.1s is the settled middle:
        # 0.05s was measurably too tight for Alt+V on a real terminal.
        app.ttimeoutlen = 0.05
        app.timeoutlen = 0.1
        return app

    def _escape_leaves_panel(self, event) -> bool:
        """Unwind one panel layer; True when Esc was spent doing it.

        Strictly one level per press, innermost first: an armed kill
        confirmation is only retracted, an open panel is only closed (focus
        stays on the chip, so the next Esc walks the pre-existing chain).
        """
        if self._kill_confirm is not None:
            self._disarm_kill_confirm()
            event.app.invalidate()
            return True
        if self.panel_state().expanded_chip is not None:
            self._close_panel()
            event.app.invalidate()
            return True
        return False

    def _escape_leaves_chips(self, event) -> bool:
        """Release status-row chip focus; True when Esc was spent doing it.

        Esc already means several things at this prompt, so this layer is
        strictly additive and exactly one level deep: it fires only while a
        chip is focused — a state that did not exist before — and only returns
        the focus to the input. Panel layers (armed kill, open panel) unwind
        first via _escape_leaves_panel, one level per press, so Esc never
        costs the user more than one press per layer to get back to typing.
        """
        if not self._chip_focused():
            return False
        self._blur_chip()
        event.app.invalidate()
        return True

    def _escape_once(self, event) -> None:
        """One Esc press: retract the newest queued line, else request a stop."""
        if self._pending:
            self._pending.pop()
            if not self._pending:
                self._item_event.clear()
            self.request_urgent_redraw(event.app)
        else:
            self.stop_event.set()
            event.app.invalidate()

    def _build_keys(self) -> KeyBindings:
        kb = KeyBindings()
        chip_focused = Condition(self._chip_focused)
        panel_open = Condition(self._panel_open)

        # ── status-row chip navigation ───────────────────────────────────────
        # App-level bindings outrank prompt_toolkit's defaults (the merged
        # registry appends them after `_default_bindings` and the key processor
        # takes the last match), so each of these must either do the default's
        # job or be filtered to a state the default never sees. Panel-mode
        # bindings are filtered on `panel_open`; their chip-mode counterparts
        # carry `~panel_open` so exactly one layer owns each key at a time.

        @kb.add("down", filter=~has_selection & ~panel_open)
        def _down(event):
            """↓ past the newest history entry hands focus to the status row.

            prompt_toolkit exposes no "can move forward" predicate — history_forward
            decides through a private working-lines list and a search filter — so
            rather than reimplementing that judgment, delegate to the very call the
            default binding makes and take focus only when it turned out to be a
            no-op. An active selection keeps its default handler (this binding is
            filtered out of it); incremental search needs no such filter because
            this input has no search control to enter it with — the BufferControl
            below is built without one, so `start_search` is a no-op here.

            Three states refuse the handoff outright. ↓ is the way IN, so once a
            chip is focused it is spent (←/→ move, ↑/Esc leave) rather than
            snapping the selection back to the first chip. A draft in the box
            keeps the focus: ↓ used to be a plain no-op there, so taking focus
            would turn the very next Enter from "send this message" into "open a
            panel" with nothing but a chip's background color to say why. And a
            completion menu owns ↓ outright.
            """
            buffer = self._buffer
            if self._chip_focused():
                return
            if buffer.complete_state is not None:
                buffer.auto_down(count=event.arg)  # the completion menu owns ↓
                return
            before = (buffer.working_index, buffer.text, buffer.cursor_position)
            buffer.auto_down(count=event.arg)
            if (buffer.working_index, buffer.text, buffer.cursor_position) != before:
                return
            chips = self._nav_chips()
            if chips and not buffer.text.strip():
                # Taking focus is a deliberate action with a visible effect, so
                # it disarms the exit confirmation like every other one (Shift+Tab,
                # Ctrl+L, paste). Without this the chips would stay hidden behind
                # the confirmation hint while the focus — and any panel Enter then
                # opened — sat on a row the user cannot see. Plain ↓ navigation
                # above still does NOT disarm: that keeps the module's rule that
                # cursor motion alone is not an "I'm still here".
                self._disarm_exit_confirm()
                self._focused_chip = chips[0]
                event.app.invalidate()

        @kb.add("right", filter=chip_focused & ~panel_open)
        @kb.add("left", filter=chip_focused & ~panel_open)
        def _cycle_chip(event):
            # Moves the highlight only; opening is Enter's job.
            chips = self._nav_chips()
            if not chips or self._focused_chip not in chips:
                return
            step = 1 if event.key_sequence[-1].key == "right" else -1
            self._focused_chip = chips[(chips.index(self._focused_chip) + step) % len(chips)]
            event.app.invalidate()

        @kb.add("enter", filter=chip_focused & ~panel_open)
        def _open_chip_panel(event):
            # Enter opens the focused group's panel. The panel is modal (the
            # input box hides for its lifetime), so exactly one group can be
            # open at a time. Enter belongs to the chip here, not to the
            # buffer: the input is not where the user is (and ↓ refuses the
            # handoff while a draft exists, so there is never a message to
            # lose).
            self._expanded_chip = self._focused_chip
            self._panel_selected = 0
            self._disarm_kill_confirm()
            event.app.invalidate()

        @kb.add("enter", filter=panel_open)
        def _close_chip_panel(event):
            self._close_panel()
            event.app.invalidate()

        @kb.add("up", filter=chip_focused & ~panel_open)
        def _leave_chips(event):
            self._blur_chip()
            event.app.invalidate()

        # ── modal task panel ─────────────────────────────────────────────────

        @kb.add("down", filter=panel_open)
        @kb.add("up", filter=panel_open)
        def _panel_move(event):
            # Row selection, clamped (no wraparound: the list shifts on its
            # own as tasks finish, and a wrap would make an edge press jump to
            # the far end mid-shift). Any movement press retracts an armed
            # kill — the confirmation is for the row the user was JUST on.
            state = self.panel_state()
            if state.expanded_chip is None:
                return
            self._disarm_kill_confirm()
            ids = self._panel_task_ids(state.expanded_chip)
            if ids:
                step = 1 if event.key_sequence[-1].key == "down" else -1
                self._panel_selected = max(0, min(len(ids) - 1, state.selected_index + step))
            event.app.invalidate()

        @kb.add("right", filter=panel_open)
        @kb.add("left", filter=panel_open)
        def _panel_switch_group(event):
            # Under the one-open-panel model ←/→ switch which group the panel
            # shows (focus moves with it); selection and any armed kill reset —
            # they describe rows of the group being left.
            chips = self._nav_chips()
            state = self.panel_state()
            if not chips or state.expanded_chip not in chips:
                return
            step = 1 if event.key_sequence[-1].key == "right" else -1
            target = chips[(chips.index(state.expanded_chip) + step) % len(chips)]
            if target != state.expanded_chip:
                self._focused_chip = target
                self._expanded_chip = target
                self._panel_selected = 0
                self._disarm_kill_confirm()
            event.app.invalidate()

        @kb.add("x", filter=panel_open)
        def _kill_selected(event):
            # Two presses to kill, keyed by task_id: if the list drifted (a
            # task finished and the rows shifted) between the presses, the
            # second press re-arms on whatever is selected NOW instead of
            # killing it — an index-keyed confirm would.
            state = self.panel_state()
            if state.expanded_chip is None:
                return
            ids = self._panel_task_ids(state.expanded_chip)
            if not ids:
                return
            task_id = ids[min(state.selected_index, len(ids) - 1)]
            if state.kill_confirm_task_id == task_id:
                self._disarm_kill_confirm()
                self._request_kill(state.expanded_chip, task_id)
            else:
                self._arm_kill_confirm(task_id)
            event.app.invalidate()

        @kb.add(Keys.BracketedPaste, filter=panel_open)
        @kb.add("c-y", filter=panel_open)
        @kb.add("c-i", filter=panel_open)
        @kb.add("<any>", filter=panel_open)
        def _panel_swallow(event):
            # The input box is hidden but still holds keyboard focus. The
            # <any> layer only outranks the library's default self-insert
            # (also <any>, and app bindings sort later); EXACT default
            # bindings outrank any <any>, so every text-INSERTING exact
            # default needs its own swallow here: bracketed paste (the
            # terminal ⌘V path) and the emacs yank would otherwise type into
            # the invisible buffer. Tab is swallowed so the completion
            # machinery never wakes; the remaining exact editing defaults
            # (c-a/c-k/backspace…) are no-ops on the guaranteed-empty hidden
            # buffer and stay unbound.
            pass

        @kb.add("s-tab")
        def _toggle(event):
            self._disarm_exit_confirm()
            self._cycle_approval_mode()
            event.app.invalidate()

        @kb.add("c-l", filter=~panel_open)
        def _clear_input(event):
            self._disarm_exit_confirm()
            self._buffer_epoch += 1  # cleared draft; in-flight pastes miss it
            # The abandoned draft's pasted images die with it — a re-typed or
            # history-recalled "[image #N]" must never re-bind them.
            self._draft_attachments.clear()
            self._buffer.reset()
            event.app.invalidate()

        @kb.add("c-j", filter=~panel_open)
        def _insert_newline(event):
            self._buffer.insert_text("\n")

        @kb.add("c-v", filter=~panel_open)
        @kb.add("escape", "v", filter=~panel_open)
        async def _paste(event):
            # Async handler: the clipboard read shells out to an OS utility, so
            # it runs in a thread and never blocks the UI event loop. Alt+V is
            # encoded as Escape,V by both VT and native Win32 input; unlike
            # Ctrl+V, Windows Terminal does not intercept it. The longer binding
            # wins when both keys arrive together; a lone Esc still flushes on
            # its own (see the two timeouts in _build_app) and keeps its behavior
            # below.
            self._disarm_exit_confirm()
            await self._paste_from_clipboard()
            event.app.invalidate()

        @kb.add("escape")
        def _stop(event):
            if self._exit_confirm_active:
                # Esc is the cancel key: while the exit confirmation is armed it
                # only takes that back. Falling through would also retract a
                # queued line or request a stop — destructive for a keystroke
                # the user meant as "never mind".
                self._disarm_exit_confirm()
                return
            if self._escape_leaves_panel(event):
                return
            if self._escape_leaves_chips(event):
                return
            self._escape_once(event)

        @kb.add("escape", "escape")
        def _rollback_shortcut(event):
            # Double-Esc opens /rollback, but only where a single Esc would have
            # nothing to do. Its earlier version fired while the user was
            # double-tapping Esc to retract queued lines; each branch below
            # therefore keeps the plain-Esc meaning whenever one exists, and
            # only the idle case (empty queue, no running turn) is reinterpreted.
            if self._exit_confirm_active:
                # The one branch that does NOT replay both presses: Esc is the
                # cancel key here, and _stop() already refuses to fall through
                # for exactly one press. Consuming both keeps "never mind" from
                # also retracting a line or requesting a stop.
                self._disarm_exit_confirm()
                return
            if self._panel_open():
                # Both presses were aimed at the panel: cancel any armed kill
                # and close it, nothing more. Focus stays on the chip, and
                # /rollback never opens from keystrokes spent on the panel.
                self._close_panel()
                event.app.invalidate()
                return
            if self._chip_focused():
                # The first press returns focus to the input; the second is
                # then an ordinary idle Esc, so replay it through the normal
                # chain. Falling straight through to /rollback would open a
                # destructive screen from a keystroke the user aimed at the
                # status row.
                self._escape_leaves_chips(event)
                self._escape_once(event)
                return
            if self._pending:
                self._escape_once(event)  # retract two lines: one per keystroke
                self._escape_once(event)
                return
            if self._is_turn_active is not None and self._is_turn_active():
                # One call covers both presses: the queue is empty by here, so
                # _escape_once() only sets stop_event, which is idempotent.
                self._escape_once(event)
                return
            # Queued like a typed command, so the REPL dispatches it through the
            # ordinary command path (and echoes it) with no extra plumbing.
            self._submit("/rollback")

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
            self._buffer_epoch += 1  # cleared draft; in-flight pastes miss it
            self._draft_attachments.clear()  # abandoned pastes die with the draft
            self._buffer.reset()  # clear the half-typed line (bash-like Ctrl-C)
            if key == "c-c" and not self._exit_confirm_active:
                # First idle Ctrl+C clears the line and asks for confirmation;
                # the app keeps running, so the prompt does not even blink.
                self._arm_exit_confirm()
                return
            # Ctrl+D stays a one-press EOF (bash semantics); Ctrl+C got here as
            # the confirming second press.
            self._disarm_exit_confirm()
            self._signal_interrupt(EOFError() if key == "c-d" else KeyboardInterrupt())
            # Exit this app run; the loop re-runs it (a fresh prompt) because
            # _active stays set, so the prompt survives even if the REPL continues.
            event.app.exit(exception=_PauseSignal())

        return kb
