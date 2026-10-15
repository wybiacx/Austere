"""常驻输入框的全部键位绑定。

`ReplInputController` 只负责状态与布局；「哪个键做什么」是另一件事，单独成文件
（`input_app.py` 曾因此超出行数阈值）。函数体只碰 controller 的字段与
方法——同目录兄弟模块读实现细节是包内约定，结构守卫按目录放行。

App 级绑定压过 prompt_toolkit 的默认绑定（合并后的注册表把它们追加在
`_default_bindings` 之后，键处理器取最后一个匹配），所以下面每一条要么自己干了
默认那条的活，要么被 filter 限制在默认绑定看不到的状态里。
"""

from __future__ import annotations

from prompt_toolkit.application.current import get_app
from prompt_toolkit.filters import Condition, has_selection
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys

from austere.tui.controls.input_compat import is_shift_enter


def build_input_key_bindings(controller) -> KeyBindings:
    """`controller` 是 `ReplInputController`；刻意不 import 它的类型。

    边是 `input_app → input_keys`（是它来调这个工厂），反过来 import 回去就成环，
    而结构守卫既禁函数内 import、也认 `if TYPE_CHECKING` 块里的模块级 import。
    """
    kb = KeyBindings()
    chip_focused = Condition(controller._chip_focused)
    panel_open = Condition(controller._panel_open)

    @kb.add("escape", filter=Condition(lambda: controller.chat_selection.active), eager=True)
    def _cancel_selection(event):
        controller.chat_selection.cancel()

    @kb.add("pageup", filter=~panel_open)
    @kb.add("pagedown", filter=~panel_open)
    def _scroll_chat(event):
        controller.chat_selection.cancel()
        direction = -1 if event.key_sequence[-1].key == Keys.PageUp else 1
        controller.viewport.scroll(direction * max(1, controller.viewport.height - 1))
        event.app.invalidate()

    @kb.add("c-home", filter=~panel_open)
    def _chat_home(event):
        controller.chat_selection.cancel()
        controller.viewport.home()
        event.app.invalidate()

    @kb.add("c-end", filter=~panel_open)
    def _chat_end(event):
        controller.chat_selection.cancel()
        controller.viewport.end()
        event.app.invalidate()

    @kb.add("c-o", filter=~panel_open)
    def _toggle_details(event):
        controller._disarm_exit_confirm()
        controller.chat_selection.cancel()
        controller.viewport.cancel_reflow_anchor()
        controller.transcript.set_expanded(not controller.transcript.expanded)
        controller.details.flash_hint(event.app.invalidate)
        event.app.invalidate()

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
        buffer = controller._buffer
        if controller._chip_focused():
            return
        if buffer.complete_state is not None:
            buffer.auto_down(count=event.arg)  # the completion menu owns ↓
            return
        before = (buffer.working_index, buffer.text, buffer.cursor_position)
        buffer.auto_down(count=event.arg)
        if (buffer.working_index, buffer.text, buffer.cursor_position) != before:
            return
        chips = controller._nav_chips()
        if chips and not buffer.text.strip():
            # Taking focus is a deliberate action with a visible effect, so
            # it disarms the exit confirmation like every other one (Shift+Tab,
            # Ctrl+L, paste). Without this the chips would stay hidden behind
            # the confirmation hint while the focus — and any panel Enter then
            # opened — sat on a row the user cannot see. Plain ↓ navigation
            # above still does NOT disarm: that keeps the module's rule that
            # cursor motion alone is not an "I'm still here".
            controller._disarm_exit_confirm()
            controller._focused_chip = chips[0]
            event.app.invalidate()

    @kb.add("right", filter=chip_focused & ~panel_open)
    @kb.add("left", filter=chip_focused & ~panel_open)
    def _cycle_chip(event):
        # Moves the highlight only; opening is Enter's job. Clamped, like every
        # other list surface (D7) — and like the panel's group switch below,
        # which walks this same chip list.
        #
        # No vim aliases here, unlike the three bufferless list controls: the
        # input box is still visible and focused while a chip carries the
        # highlight, so `h`/`j`/`k`/`l` belong to the buffer (typing one also
        # drops the chip focus, via _on_text_changed). Digits are the buffer's
        # for the same reason.
        chips = controller._nav_chips()
        if not chips or controller._focused_chip not in chips:
            return
        step = 1 if event.key_sequence[-1].key == "right" else -1
        index = chips.index(controller._focused_chip) + step
        if not 0 <= index < len(chips):
            return
        controller._focused_chip = chips[index]
        event.app.invalidate()

    @kb.add("enter", filter=chip_focused & ~panel_open)
    def _open_chip_panel(event):
        # Enter opens the focused group's panel. The panel is modal (the
        # input box hides for its lifetime), so exactly one group can be
        # open at a time. Enter belongs to the chip here, not to the
        # buffer: the input is not where the user is (and ↓ refuses the
        # handoff while a draft exists, so there is never a message to
        # lose).
        controller._expanded_chip = controller._focused_chip
        controller._panel_selected = 0
        controller._disarm_kill_confirm()
        event.app.invalidate()

    @kb.add("enter", filter=panel_open)
    def _panel_enter(event):
        # Enter is the list row's primary action: open that task's detail
        # page (D48). On the detail page it goes back, like Esc, so the key
        # that went in is also a way out.
        if controller.panel_state().detail_task_id is None:
            controller._open_detail()
        else:
            controller._close_detail()
        event.app.invalidate()

    @kb.add("up", filter=chip_focused & ~panel_open)
    def _leave_chips(event):
        controller._blur_chip()
        event.app.invalidate()

    # ── modal task panel ─────────────────────────────────────────────────

    # The panel is one of the three bufferless list controls, so it carries the
    # shared navigation convention (D7): hjkl alias the arrows, 1-9
    # jump straight to a row, and the edges clamp. Exact bindings outrank the
    # `<any>` swallow below (prompt_toolkit sorts matches with fewer Keys.Any
    # last, and the processor takes the last match), so these keep working
    # while the hidden buffer stays untouched.
    @kb.add("down", filter=panel_open)
    @kb.add("j", filter=panel_open)
    @kb.add("up", filter=panel_open)
    @kb.add("k", filter=panel_open)
    def _panel_move(event):
        # Row selection, clamped (no wraparound: the list shifts on its
        # own as tasks finish, and a wrap would make an edge press jump to
        # the far end mid-shift). Any movement press retracts an armed
        # kill — the confirmation is for the row the user was JUST on. The
        # detail page shows one task and has no rows to move between.
        state = controller.panel_state()
        if state.expanded_chip is None or state.detail_task_id is not None:
            return
        controller._disarm_kill_confirm()
        ids = controller._panel_task_ids(state.expanded_chip)
        if ids:
            step = 1 if event.key_sequence[-1].key in ("down", "j") else -1
            controller._panel_selected = max(0, min(len(ids) - 1, state.selected_index + step))
        event.app.invalidate()

    @kb.add("left", filter=panel_open)
    @kb.add("h", filter=panel_open)
    def _panel_back(event):
        # ←/→ walk the panel's depth (D55): ← goes up one level — detail page
        # to list, list to closed panel (focus stays on the chip, as with
        # Esc). It is a move key like ↑↓, so an armed kill is retracted in the
        # same press rather than costing a press of its own the way Esc does.
        controller._disarm_kill_confirm()
        if controller.panel_state().detail_task_id is not None:
            controller._close_detail()
        else:
            controller._close_panel()
        event.app.invalidate()

    @kb.add("right", filter=panel_open)
    @kb.add("l", filter=panel_open)
    def _panel_forward(event):
        # → goes down one level: the list row's detail page, like Enter. The
        # detail page is the deepest level, so there it does nothing (Enter
        # there goes back — → must not).
        if controller.panel_state().detail_task_id is None:
            controller._open_detail()
            event.app.invalidate()

    @kb.add("tab", filter=panel_open)
    def _panel_switch_group(event):
        # Tab switches which group the panel shows (focus moves with it);
        # selection, the detail page and any armed kill reset — they describe
        # the group being left. It cycles instead of clamping (the D7
        # exception, D55): Tab is the only switch key and only goes forward,
        # so a clamp would leave it dead after one press. This binding also
        # keeps Tab out of the hidden buffer's completion.
        chips = controller._nav_chips()
        state = controller.panel_state()
        if len(chips) < 2 or state.expanded_chip not in chips:
            return
        index = (chips.index(state.expanded_chip) + 1) % len(chips)
        controller._focused_chip = chips[index]
        controller._expanded_chip = chips[index]
        controller._panel_selected = 0
        controller._panel_detail = None
        controller._disarm_kill_confirm()
        event.app.invalidate()

    for digit_index in range(9):

        @kb.add(str(digit_index + 1), filter=panel_open)
        def _panel_pick(event, index=digit_index):
            # The shared digit rule is "jump to row N and take that row's
            # primary action". Here the rule lands on the selection alone:
            # the detail page is one Enter away, and a digit must never be one
            # keystroke away from killing a task (that costs two presses of
            # `x`). On the detail page there are no rows to jump to.
            state = controller.panel_state()
            if state.expanded_chip is None or state.detail_task_id is not None:
                return
            ids = controller._panel_task_ids(state.expanded_chip)
            if index >= len(ids):
                return
            controller._disarm_kill_confirm()  # a jump is a move, like ↑↓
            controller._panel_selected = index
            event.app.invalidate()

    @kb.add("x", filter=panel_open)
    def _kill_selected(event):
        # Two presses to kill, keyed by task_id: if the list drifted (a
        # task finished and the rows shifted) between the presses, the
        # second press re-arms on whatever is selected NOW instead of
        # killing it — an index-keyed confirm would.
        state = controller.panel_state()
        if state.expanded_chip is None:
            return
        ids = controller._panel_task_ids(state.expanded_chip)
        if state.detail_task_id is not None:
            # The detail page's task, and only while it still runs.
            if state.detail_task_id not in ids:
                return
            task_id = state.detail_task_id
        elif not ids:
            return
        else:
            task_id = ids[min(state.selected_index, len(ids) - 1)]
        if state.kill_confirm_task_id == task_id:
            controller._disarm_kill_confirm()
            controller._request_kill(state.expanded_chip, task_id)
        else:
            controller._arm_kill_confirm(task_id)
        event.app.invalidate()

    @kb.add(Keys.BracketedPaste, filter=panel_open)
    @kb.add("c-y", filter=panel_open)
    @kb.add("c-o", filter=panel_open)
    @kb.add("<any>", filter=panel_open)
    def _panel_swallow(event):
        # The input box is hidden but still holds keyboard focus. The
        # <any> layer only outranks the library's default self-insert
        # (also <any>, and app bindings sort later); EXACT default
        # bindings outrank any <any>, so every text-INSERTING exact
        # default needs its own swallow here: bracketed paste (the
        # terminal ⌘V path) and the emacs yank would otherwise type into
        # the invisible buffer. Tab is taken by the group switch above, so
        # the completion machinery never wakes; the remaining exact editing defaults
        # (c-a/c-k/backspace…) are no-ops on the guaranteed-empty hidden
        # buffer and stay unbound.
        pass

    @kb.add("s-tab")
    def _toggle(event):
        controller._disarm_exit_confirm()
        controller._cycle_approval_mode()
        event.app.invalidate()

    @kb.add("c-l", filter=~panel_open)
    def _clear_input(event):
        controller._disarm_exit_confirm()
        controller._buffer_epoch += 1  # cleared draft; in-flight pastes miss it
        # The abandoned draft's pasted images die with it — a re-typed or
        # history-recalled "[image #N]" must never re-bind them.
        controller._draft_attachments.clear()
        controller._buffer.reset()
        event.app.invalidate()

    @Condition
    def shift_enter_in_input():
        app = get_app()
        keys = app.key_processor.key_buffer
        # Filter before dispatch: returning from an Enter handler would swallow
        # ordinary Enter rather than letting the library's accept binding run.
        return app.layout.current_buffer is controller._buffer and bool(keys) and is_shift_enter(keys[0])

    @kb.add("enter", filter=~chip_focused & ~panel_open & shift_enter_in_input)
    @kb.add("c-j", filter=~panel_open)
    def _insert_newline(event):
        controller._buffer.insert_text("\n")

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
        controller._disarm_exit_confirm()
        await controller._paste_from_clipboard()
        event.app.invalidate()

    @kb.add("escape")
    def _stop(event):
        if controller._exit_confirm_active:
            # Esc is the cancel key: while the exit confirmation is armed it
            # only takes that back. Falling through would also retract a
            # queued line or request a stop — destructive for a keystroke
            # the user meant as "never mind".
            controller._disarm_exit_confirm()
            return
        if controller._escape_leaves_panel(event):
            return
        if controller._escape_leaves_chips(event):
            return
        controller._escape_once(event)

    @kb.add("escape", "escape")
    def _rollback_shortcut(event):
        # Double-Esc opens /rollback, but only where a single Esc would have
        # nothing to do. Its earlier version fired while the user was
        # double-tapping Esc to retract queued lines; each branch below
        # therefore keeps the plain-Esc meaning whenever one exists, and
        # only the idle case (empty queue, no running turn) is reinterpreted.
        if controller._exit_confirm_active:
            # The one branch that does NOT replay both presses: Esc is the
            # cancel key here, and _stop() already refuses to fall through
            # for exactly one press. Consuming both keeps "never mind" from
            # also retracting a line or requesting a stop.
            controller._disarm_exit_confirm()
            return
        if controller._panel_open():
            # Both presses were aimed at the panel: cancel any armed kill
            # and close it, nothing more. Focus stays on the chip, and
            # /rollback never opens from keystrokes spent on the panel.
            controller._close_panel()
            event.app.invalidate()
            return
        if controller._chip_focused():
            # The first press returns focus to the input; the second is
            # then an ordinary idle Esc, so replay it through the normal
            # chain. Falling straight through to /rollback would open a
            # destructive screen from a keystroke the user aimed at the
            # status row.
            controller._escape_leaves_chips(event)
            controller._escape_once(event)
            return
        if controller._pending:
            controller._escape_once(event)  # retract two lines: one per keystroke
            controller._escape_once(event)
            return
        if controller._is_turn_active is not None and controller._is_turn_active():
            # One call covers both presses: the queue is empty by here, so
            # _escape_once() only sets stop_event, which is idempotent.
            controller._escape_once(event)
            return
        # Queued like a typed command, so the REPL dispatches it through the
        # ordinary command path (and echoes it) with no extra plumbing.
        controller._submit("/rollback")

    @kb.add("c-c")
    @kb.add("c-d")
    def _interrupt(event):
        key = event.key_sequence[-1].key
        if key == "c-c" and controller._is_turn_active is not None and controller._is_turn_active():
            # While a turn is executing, Ctrl+C means "stop the turn" (same
            # as Esc) — muscle memory from other CLIs. It never retracts
            # queued type-ahead and keeps any half-typed input intact.
            controller.stop_event.set()
            event.app.invalidate()
            return
        controller._buffer_epoch += 1  # cleared draft; in-flight pastes miss it
        controller._draft_attachments.clear()  # abandoned pastes die with the draft
        controller._buffer.reset()  # clear the half-typed line (bash-like Ctrl-C)
        if key == "c-c" and not controller._exit_confirm_active:
            # First idle Ctrl+C clears the line and asks for confirmation;
            # the app keeps running, so the prompt does not even blink.
            controller._arm_exit_confirm()
            return
        # Ctrl+D stays a one-press EOF (bash semantics); Ctrl+C got here as
        # the confirming second press.
        controller._disarm_exit_confirm()
        controller._signal_interrupt(EOFError() if key == "c-d" else KeyboardInterrupt())
        # The REPL decides whether to leave; do not cycle the alternate screen
        # just to deliver EOF/interrupt to its input waiter.
        event.app.invalidate()

    return kb
