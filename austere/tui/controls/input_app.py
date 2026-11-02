"""ReplInputController — the single persistent prompt_toolkit input owner.

The TTY session keeps ONE full-screen Application alive. A retained transcript
viewport owns history scrolling; input and execution status stay below it.

Layout::

    <spinner / streaming tool-output tail>   ← live region, only while executing
    ──────────────────────────────────────   ← top rule
    › the user's input                        ← editable buffer
    ──────────────────────────────────────   ← bottom rule
    manual   deepseek-v4-pro · max      ━━──────── 18%   ← persistent status row

While a background-task panel is expanded (Enter on a focused status-row
chip) the rules and input box give way to a framed panel (controls/panel.py)
and the panel is modal: ↑↓ (or k/j) select a task, ←→ (or h/l) switch groups,
1-9 jump to a row, `x` twice kills, Esc/Enter closes — one function at a time.

Lifecycle
=========
- The Application runs persistently; the Enter `accept_handler` pushes the line
  onto `submissions` and clears the buffer WITHOUT exiting, so the prompt never
  disappears. `read_prompt()` drains that queue (lines typed during execution
  simply queue for the next turn — type-ahead).
- `stop_event` is set by Esc; `wait_for_stop_signal()` awaits it.
- Modal dialogs occupy the bottom region or a full-screen review and resolve a
  Future in this same Application; closing one restores input without restarting stdin.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from typing import Protocol

from prompt_toolkit.application import Application
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import AnyFormattedText
from prompt_toolkit.key_binding import ConditionalKeyBindings, DynamicKeyBindings, merge_key_bindings
from prompt_toolkit.layout import Layout
from prompt_toolkit.layout.containers import (
    ConditionalContainer,
    DynamicContainer,
    Float,
    FloatContainer,
    HSplit,
    Window,
    WindowAlign,
)
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.layout.menus import CompletionsMenu

from austere.app.attachments import AttachmentSpec, PromptSubmission, validate_attachment_spec
from austere.app.frontend import MAX_IMAGE_ATTACHMENT_BYTES
from austere.tui import messages
from austere.tui.clipboard import empty_clipboard_hint, read_clipboard
from austere.tui.controls.chat_copy import ChatCopy, RemoteCopyResult
from austere.tui.controls.chat_selection import ChatSelection, ChatWindow
from austere.tui.controls.completion import V2CommandCompleter
from austere.tui.controls.details import DetailController, OutputReader
from austere.tui.controls.history import create_input_history
from austere.tui.controls.input_keys import build_input_key_bindings
from austere.tui.controls.input_terminal import terminal_input
from austere.tui.controls.modal import ModalHost, ModalPanel
from austere.tui.controls.panel import PanelView, background_panel
from austere.tui.controls.style import PROMPT_STYLE, PROMPT_STYLE_TRANSFORMATION, prompt_color_depth
from austere.tui.controls.transcript import TranscriptControl, execution_cursor
from austere.tui.layout import count_phrase
from austere.tui.theme import GLYPHS
from austere.tui.transcript.model import TranscriptStore
from austere.tui.transcript.viewport import TranscriptViewport

# Idle Ctrl+C is a two-step exit: the first press clears the line and arms this
# confirmation, which takes the status row over; the second press interrupts for
# real. Text edits (through the buffer hook) and every key handler registered
# below disarm it, so a stray Ctrl+C never leaves the REPL. Navigation-only
# default bindings (arrows, Home/End, Tab) do not — on the line Ctrl+C just
# cleared they do nothing anyway, and the timeout is the backstop.
EXIT_CONFIRM_TIMEOUT = 2.0


def exit_confirm_hint() -> str:
    """Ctrl+C 二次确认提示。不做模块级常量：那会把 locale 固化在 import 期，
    D12 的来源接线一落地就失效。"""
    return messages.hint("controls.input.exit_confirm")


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
    # The task whose detail page is open inside the expanded group (D48).
    detail_task_id: str | None = None


class SteerAcceptanceLike(Protocol):
    """Shape of ``AgentSession.accept_steer``'s result the box relies on."""

    status: str
    steer_id: str


class _PauseSignal(BaseException):
    """Private shutdown signal that never escapes into the REPL."""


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
        background_panel: Callable[[], PanelView | None] | None = None,
        open_task_detail: Callable[[str, str], bool] | None = None,
        transcript: TranscriptStore | None = None,
        on_first_render: Callable[[], None] | None = None,
        read_tool_output: OutputReader | None = None,
        steer: Callable[[str], SteerAcceptanceLike] | None = None,
    ) -> None:
        # Pending type-ahead submissions awaiting the next turn. A plain list
        # (not a Queue) so the box can display them and Esc can retract the
        # last one. Each entry carries its own attachments — with type-ahead a
        # paste must bind to the message being typed, not "the next turn".
        self._pending: list[PromptSubmission] = []
        # `/steer <text>` typed during a running turn goes straight to the
        # session (it must not wait in _pending for the turn to end). Accepted
        # steer shows as (steer_id, text) rows until its user_steered event
        # lands, or until the turn returns it to the draft.
        self._steer = steer
        self._steers: list[tuple[str, str]] = []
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
        # A new conversation also discards paste feedback, not only its content.
        self._conversation_epoch = 0
        # Idle Ctrl+C exit confirmation (see exit_confirm_hint). Editing the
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
        # opens/closes; the panel then carries the shared list-navigation
        # convention (↑↓/kj select a row, ←→/hl switch groups, 1-9 jump to a
        # row, edges clamp), and `x` pressed twice kills the selected task —
        # deliberately outside that convention. The kill confirmation is keyed by
        # task_id, never by row index — tasks finish on their own clock and a
        # drifted list must re-arm instead of killing whatever slid under the
        # cursor. `panel_task_ids` maps a group key to its ordered task ids
        # (same source the panel renders from); `request_kill` fires the actual
        # kill (fire-and-forget — the panel never blocks on the outcome).
        # `background_panel` is the open group's framed view (D48), rendered in
        # place of the input sandwich. `open_task_detail` is asked before a
        # detail page opens: it captures the task's snapshot then, and says
        # False when there is none to show (the task already left the registry).
        self._nav_chips = nav_chips or (lambda: ())
        self._panel_task_ids = panel_task_ids or (lambda key: ())
        self._request_kill = request_kill or (lambda key, task_id: None)
        self._background_panel = background_panel or (lambda: None)
        self._open_task_detail = open_task_detail or (lambda key, task_id: True)
        self._focused_chip: str | None = None
        self._expanded_chip: str | None = None
        self._panel_selected = 0
        self._panel_detail: str | None = None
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
        self.transcript = transcript if transcript is not None else TranscriptStore()
        self.modal = ModalHost()
        self.viewport = TranscriptViewport(
            self.transcript,
            visible_count=lambda: self.transcript.body_count if self.modal.active else len(self.transcript.blocks),
        )
        self.details = DetailController(self.transcript, read_tool_output)
        self.viewport.on_present = self.details.presented
        self.chat_selection = ChatSelection(self.viewport)
        self.chat_copy = ChatCopy(self.transcript, self._notify, self.invalidate, send_remote=self._send_remote_copy)
        self.chat_selection.on_copy = self.chat_copy.submit
        self._app: Application = self._build_app()
        self._app.after_render += self.chat_selection.after_render
        if on_first_render is not None:

            def first_render(_app: Application) -> None:
                nonlocal on_first_render
                # Event iterates its live handler list; removing ourselves here
                # would skip the next subscriber on this same frame.
                if on_first_render is not None:
                    callback, on_first_render = on_first_render, None
                    callback()

            self._app.after_render += first_render
        self.transcript.on_change = self.invalidate
        self._loop_task: asyncio.Task[None] | None = None
        self._active = asyncio.Event()
        self._active.set()
        self._interrupt: BaseException | None = None
        self._closed = False

    def _send_remote_copy(self, sequence: str) -> RemoteCopyResult:
        app = self._app
        if self._closed or not app.is_running or app.is_done:
            return "cancelled"
        try:
            if os.environ.get("TERM") == "dumb" or not os.isatty(app.output.fileno()):
                return "remote_unavailable"
        except (OSError, ValueError, NotImplementedError):
            return "remote_unavailable"
        # stdout/stderr are routed into the transcript. Only the Application owns
        # the real terminal; no await may let rendering split this control string.
        app.output.write_raw(sequence)
        app.output.flush()
        return "sent"

    async def show_modal(self, panel: ModalPanel):
        self.chat_selection.cancel()
        return await self.modal.show(self._app, panel)

    # ── lifecycle ────────────────────────────────────────────────────────────

    def start(self) -> None:
        if self.running:
            return
        self._closed = False
        self._active.set()
        self._loop_task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        """Release terminal ownership at shutdown, including any pending modal."""
        self.chat_selection.close()
        self.modal.cancel()
        self._closed = True
        self._active.set()
        self._exit_app()
        if self._loop_task is not None:
            with suppress(asyncio.CancelledError):
                await self._loop_task
        self._loop_task = None
        await self.chat_copy.close()
        await self.details.close()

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

    def reset_conversation(self) -> None:
        self._conversation_epoch += 1
        self._buffer_epoch += 1
        self._pending.clear()
        self._steers.clear()
        if not self._interrupt_pending:
            self._item_event.clear()
        self._draft_attachments.clear()
        self._buffer.reset()
        self._disarm_exit_confirm()
        self._close_panel()
        self._blur_chip()
        self.chat_selection.cancel()
        self.chat_copy.reset()
        self.invalidate()

    def invalidate(self) -> None:
        self.details.synchronize()
        if self.chat_selection.selection is not None and not self.chat_selection.selection.valid:
            self.chat_selection.cancel()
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

        An open detail page is the one exception to closing with the group:
        the user is reading that task, and its end — often the very thing
        they opened it to watch — must not yank the page away. It stays open
        on its last snapshot until the user leaves it.
        """
        chips = set(self._nav_chips())
        if self._focused_chip is not None and self._focused_chip not in chips:
            self._focused_chip = None
        if self._expanded_chip is not None and self._expanded_chip not in chips and self._panel_detail is None:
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
            detail_task_id=self._panel_detail,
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
        self._panel_detail = None
        self._disarm_kill_confirm()

    def _open_detail(self) -> None:
        """Open the selected task's detail page; a no-op on an empty group.

        A task that left the registry before its snapshot was taken has no
        page to show: the list stays, and `panel_state` closes the panel if
        the group is now empty — never a hidden input with no panel in its place.
        """
        state = self.panel_state()
        if state.expanded_chip is None:
            return
        ids = self._panel_task_ids(state.expanded_chip)
        if ids:
            self._disarm_kill_confirm()
            task_id = ids[min(state.selected_index, len(ids) - 1)]
            if self._open_task_detail(state.expanded_chip, task_id):
                self._panel_detail = task_id

    def _close_detail(self) -> None:
        """Back to the list — or out of the panel if the group ended meanwhile."""
        self._panel_detail = None
        self._disarm_kill_confirm()
        if self._expanded_chip is not None and self._expanded_chip not in self._nav_chips():
            self._close_panel()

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
        conversation = self._conversation_epoch
        content = await asyncio.to_thread(read_clipboard)
        if self._conversation_epoch != conversation:
            return
        if self._buffer_epoch != epoch:
            # The draft this paste was aimed at is gone (submitted or cleared
            # while the clipboard was being read); inserting now would bind the
            # content to the WRONG message. Drop it and ask for a re-paste.
            self._notify(messages.hint("controls.input.paste_discarded"), False)
            return
        if content.kind == "image":
            data = content.data or b""
            if not data:
                self._notify(empty_clipboard_hint(), False)
                return
            if len(data) > MAX_IMAGE_ATTACHMENT_BYTES:
                limit = count_phrase(MAX_IMAGE_ATTACHMENT_BYTES, "byte")
                self._notify(messages.text("controls.input.clipboard_too_large", limit=limit), True)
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
        self._notify(empty_clipboard_hint(), False)

    def _insert_attachment_placeholder(self, spec: AttachmentSpec) -> None:
        token = f"[image #{self._image_counter}]"
        self._draft_attachments[token] = spec
        self._buffer.insert_text(f"{token} ")

    async def _run_loop(self) -> None:
        while not self._closed:
            await self._active.wait()
            if self._closed:
                break
            self.chat_copy.open()
            try:
                with terminal_input(self._app):
                    await self._app.run_async(set_exception_handler=False)
            except _PauseSignal:
                continue
            except (EOFError, KeyboardInterrupt) as exc:
                self._signal_interrupt(exc)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self.modal.cancel()
                self._signal_interrupt(exc)
                break
            finally:
                self.chat_selection.close()
                await self.chat_copy.close()

    def _accept(self, buff: Buffer) -> bool:
        # Ignore empty / whitespace-only input: Enter on a blank box is a no-op.
        if buff.text.strip():
            steer_text = self._running_turn_steer_text(buff.text)
            if steer_text is not None and self._draft_attachments_in(buff.text):
                # Text only: keep the draft (and its pasted images) intact.
                self._notify(messages.text("adapter.steer.attachments"), True)
                return True
            self.chat_selection.cancel()
            self.viewport.end()
            self._buffer_epoch += 1  # this draft is done; in-flight pastes miss it
            if steer_text is None:
                self._submit(self._build_submission(buff.text))
            elif steer_text:
                self._submit_steer(steer_text)
            else:
                self._notify(messages.text("adapter.steer.usage"), True)
        return False  # clear the buffer after accepting

    def _running_turn_steer_text(self, text: str) -> str | None:
        """The /steer argument when it must bypass the queue, else None.

        Only while a turn runs: an idle /steer is queued like any command and
        the REPL sends it as a new message. Empty string = missing argument.
        """
        if self._steer is None or self._is_turn_active is None or not self._is_turn_active():
            return None
        # Any whitespace separates the argument, as in the REPL's dispatch:
        # `/steer` then Shift+Enter is still a steer for this turn.
        parts = text.strip().split(maxsplit=1)
        if parts[0].lower() != "/steer":
            return None
        return parts[1].strip() if len(parts) > 1 else ""

    def _draft_attachments_in(self, text: str) -> bool:
        return any(token in text for token in self._draft_attachments)

    def _submit_steer(self, text: str) -> None:
        accepted = self._steer(text) if self._steer is not None else None
        if accepted is not None and accepted.status == "accepted":
            self._steers.append((accepted.steer_id, text))
            self.invalidate()
            return
        # The turn closed (or ended) before the steer arrived: it becomes the
        # next message instead of being dropped. Queue it still wrapped in
        # /steer so the REPL sends the text as a plain message — bare text
        # starting with "/" would be dispatched as a command (`/clear`!).
        self._notify(messages.text("adapter.steer.closed"), False)
        self._submit(PromptSubmission(text=f"/steer {text}"))

    def steer_landed(self, steer_id: str) -> None:
        """Drop the pending row once the steer reached the model's history."""
        self._steers = [row for row in self._steers if row[0] != steer_id]
        self.invalidate()

    def restore_steers(self, texts: Sequence[str]) -> None:
        """Put steer the turn never delivered back in front of the draft.

        The block keeps its ``/steer `` prefix: as bare text, a steer starting
        with "/" would be dispatched as a command on Enter (``/clear …`` would
        clear the conversation). With the prefix, Enter sends it as a plain
        message when idle, or as a steer if a turn is running again. The
        current draft (and its pasted attachments) is kept after it, so
        nothing the user typed meanwhile is lost.
        """
        self._steers.clear()
        if texts:
            current = self._buffer.text
            restored = "/steer " + "\n".join(texts)
            text = f"{restored}\n{current}" if current else restored
            self._buffer.text = text
            self._buffer.cursor_position = len(text)
        self.invalidate()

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
            return [("", "  "), ("class:toolbar.hint", exit_confirm_hint())]
        if self.chat_copy.hint:
            return [("", "  "), ("class:muted", self.chat_copy.hint)]
        if self.details.hint:
            return [("", "  "), ("class:muted", self.details.hint)]
        return self._status_row()

    def _pending_fragments(self):
        fragments: list[tuple[str, str]] = []
        rows = [(f"{messages.text('stream.steer.pending')} > ", text) for _steer_id, text in self._steers]
        rows += [("> ", item.text) for item in self._pending]
        for index, (marker, text) in enumerate(rows):
            if index:
                fragments.append(("", "\n"))
            fragments.append(("", "  "))
            fragments.append(("class:pending.marker", marker))
            fragments.append(("class:pending", text))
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
            height=lambda: Dimension(min=1, max=max(1, self._app.output.get_size().rows // 4)),
            # Chip navigation is our own state layer, not a focusable control:
            # prompt_toolkit's focus never leaves the buffer, so the caret would
            # keep blinking in the box while ↑↓←→/Enter belong to the status
            # row. Hiding it is the only thing that says where the keys go.
            # Cursor POSITION is still reported, so the completions float keeps
            # its anchor.
            always_hide_cursor=Condition(self._chip_focused),
        )
        roomy = Condition(lambda: self._app.output.get_size().rows >= 10)
        exec_visible = Condition(lambda: bool(self._exec_region()) and (roomy() or self._panel_open()))
        exec_window = ConditionalContainer(
            Window(
                FormattedTextControl(
                    self._exec_region, get_cursor_position=lambda: execution_cursor(self._exec_region())
                ),
                always_hide_cursor=True,
                height=lambda: Dimension(max=max(1, self._app.output.get_size().rows // 3)),
                dont_extend_height=True,
                style="class:bottom-toolbar",
            ),
            filter=exec_visible,
        )
        # One blank line between the spinner/exec region and the input box.
        exec_spacer = ConditionalContainer(Window(height=1), filter=exec_visible & roomy)
        pending_window = ConditionalContainer(
            Window(
                FormattedTextControl(self._pending_fragments),
                height=Dimension(max=2),
                dont_extend_height=True,
                style="class:bottom-toolbar",
            ),
            filter=Condition(lambda: bool(self._pending or self._steers)) & roomy,
        )
        rule = ConditionalContainer(Window(height=1, char=GLYPHS["section_rule"], style="class:rule"), roomy)
        # The expanded task panel is modal: one function at a time, so the
        # whole input sandwich (rules included) yields its rows to the panel
        # and comes back the moment the panel closes — the filter reads the
        # same reconciled state the keys and renderers use, so a group
        # finishing its last task restores the box without a keystroke.
        input_section = ConditionalContainer(
            HSplit([rule, input_window, rule]),
            filter=Condition(lambda: not self._panel_open()),
        )
        panel_section = ConditionalContainer(
            background_panel(self._background_panel),
            filter=Condition(lambda: self._panel_open() and self._background_panel() is not None),
        )
        status_window = Window(
            FormattedTextControl(self._status_fragments),
            height=1,
            style="class:bottom-toolbar",
        )
        # Status row sits just below the input box, then one blank line.
        bottom_spacer = ConditionalContainer(Window(height=1), roomy)
        normal_input = Condition(lambda: not self.modal.active)
        self.chat_selection.window = ChatWindow(
            TranscriptControl(self.viewport, self.chat_selection, allow_selection=normal_input),
            wrap_lines=False,
            height=Dimension(min=0, weight=1),
        )
        chat_section = HSplit(
            [
                self.chat_selection.window,
                ConditionalContainer(
                    Window(
                        FormattedTextControl(
                            lambda: messages.hint("controls.input.unread", arrow=GLYPHS["arrow_down"])
                        ),
                        height=1,
                        align=WindowAlign.CENTER,
                        style="class:muted",
                    ),
                    filter=Condition(lambda: self.chat_selection.unread) & roomy,
                ),
            ]
        )
        input_body = HSplit([exec_window, exec_spacer, pending_window, panel_section, input_section])
        # One blank row between the chat and a docked modal (D54): the last
        # chat block — often a tool's pending placeholder naming the same call —
        # never butts against the frame. Full-screen modals have no chat above;
        # short terminals keep the row for the actions.
        modal_spacer = ConditionalContainer(
            Window(height=1),
            filter=Condition(lambda: self.modal.active and not self.modal.fullscreen) & roomy,
        )
        body = HSplit(
            [
                ConditionalContainer(chat_section, Condition(lambda: not self.modal.fullscreen)),
                modal_spacer,
                DynamicContainer(lambda: self.modal.display if self.modal.active else input_body),
                ConditionalContainer(status_window, normal_input),
                ConditionalContainer(bottom_spacer, normal_input),
            ]
        )
        root = FloatContainer(
            content=body,
            floats=[
                Float(
                    xcursor=True,
                    ycursor=True,
                    content=ConditionalContainer(
                        CompletionsMenu(max_height=8, scroll_offset=1),
                        normal_input,
                    ),
                )
            ],
        )
        app = Application(
            layout=Layout(root, focused_element=input_window),
            key_bindings=merge_key_bindings(
                [
                    ConditionalKeyBindings(build_input_key_bindings(self), normal_input),
                    DynamicKeyBindings(self.modal.key_bindings),
                ]
            ),
            style=PROMPT_STYLE,
            style_transformation=PROMPT_STYLE_TRANSFORMATION,
            color_depth=prompt_color_depth,
            full_screen=True,
            mouse_support=True,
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
        confirmation is only retracted, a detail page only returns to its
        list, an open panel is only closed (focus stays on the chip, so the
        next Esc walks the pre-existing chain).
        """
        if self._kill_confirm is not None:
            self._disarm_kill_confirm()
            event.app.invalidate()
            return True
        if self.panel_state().detail_task_id is not None:
            self._close_detail()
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
