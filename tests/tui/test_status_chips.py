"""Background-task chips on the status row, and the keyboard navigation into them."""

from __future__ import annotations

import asyncio
from os import terminal_size
from types import SimpleNamespace

import pytest

from austere.app.session import SessionStatus
from austere.app.views import ShellTaskRow, SubagentPanelRow
from austere.core.tools.flow.policy import PolicySet
from austere.tui.adapter import _IDLE_CHIP_TICK_SECONDS, _LIVE_TICK_SECONDS, TerminalAdapter
from tests.helpers.tui_input_app import _active, _bindings, _ChipNavController, _controller, _press


def _status(**kwargs) -> SessionStatus:
    values = {
        "mode": "react-v2",
        "model": "deepseek-v4-pro",
        "reasoning": "max",
        "mcp_enabled": False,
        "context_tokens": 0,
        "context_limit_tokens": 0,
        "context_overflow_tokens": 0,
        "tasks": (),
    }
    values.update(kwargs)
    return SessionStatus(**values)


def _frontend(*, shells: int = 0, subagents: int = 0) -> TerminalAdapter:
    frontend = TerminalAdapter(PolicySet())
    frontend.apply_status(_status())
    frontend.shell_rows_provider = lambda: tuple(
        ShellTaskRow(f"s{i}", f"npm run dev {i}", 30.0 + i) for i in range(shells)
    )
    frontend.subagent_rows_provider = lambda: tuple(
        SubagentPanelRow(f"t{i}", "running", f"brief {i}", "thinking", 12.0 + i) for i in range(subagents)
    )
    return frontend


def _row_text(frontend: TerminalAdapter) -> str:
    return "".join(fragment for _style, fragment in frontend._bottom_toolbar())


def _event(key: str = "x"):
    return SimpleNamespace(
        app=SimpleNamespace(invalidate=lambda: None, exit=lambda **kwargs: None),
        arg=1,
        key_sequence=[SimpleNamespace(key=key)],
    )


def _ChipNav(frontend, *, focused=None, expanded=None, selected=0, confirm=None):
    frontend._controller = _ChipNavController(focused, expanded, selected, confirm)
    return frontend._controller


def _panel(frontend) -> list[str]:
    return ["".join(text for _style, text in row) for row in frontend._chip_panel_rows()]


def _nav(controller) -> tuple[str | None, str | None]:
    state = controller.panel_state()
    return state.focused_chip, state.expanded_chip


# ── chip rendering ───────────────────────────────────────────────────────────


def test_chips_show_only_non_empty_groups():
    assert "shell" not in _row_text(_frontend())
    assert "subagent" not in _row_text(_frontend())

    shell_only = _row_text(_frontend(shells=1))
    assert "1 shell" in shell_only and "subagent" not in shell_only

    both = _row_text(_frontend(shells=1, subagents=2))
    # Order is fixed (shell then subagent) so ←/→ never reshuffles under the user.
    assert both.index("1 shell") < both.index("2 subagents")


def test_chips_pluralize_and_stop_counting_finished_work():
    assert "2 shells" in _row_text(_frontend(shells=2))
    # Only RUNNING subagents count — the registry snapshot also carries
    # completed/killed records, and a chip that kept counting them would keep
    # claiming work that is over.
    frontend = _frontend()
    frontend.subagent_rows_provider = lambda: (
        SubagentPanelRow("t1", "running", "live", "", 1.0),
        SubagentPanelRow("t2", "completed", "done", "", 2.0),
        SubagentPanelRow("t3", "killed", "gone", "", 3.0),
    )
    assert "1 subagent" in _row_text(frontend)


def test_focused_chip_takes_the_highlight_style():
    frontend = _frontend(shells=1, subagents=1)
    _ChipNav(frontend, focused="subagent")

    styles = {text: style for style, text in frontend._bottom_toolbar()}
    assert styles["1 shell"] == "class:toolbar.chip"
    assert styles["1 subagent"] == "class:toolbar.chip.focused"


def test_open_panel_puts_the_key_legend_on_the_status_row():
    # The modal panel replaced the input box, so the status row is the one
    # place left to say how to drive it; a closed panel shows no legend.
    frontend = _frontend(shells=1)
    _ChipNav(frontend, focused="shell")
    assert "x kill" not in _row_text(frontend)

    _ChipNav(frontend, focused="shell", expanded="shell")
    legend = _row_text(frontend)
    # 键位名按 D22 统一为 Title case，图例与菜单/横幅同一套写法。
    assert "x kill" in legend and "esc close" in legend


def test_chips_push_the_context_gauge_down_its_existing_ladder(monkeypatch):
    # The status Window is height=1 and does not wrap, so an over-long row is
    # clipped. Chips report work the user started and can still act on, so they
    # take the width and the gauge — which already knows how to shrink — yields.
    status = _status(context_tokens=500, context_limit_tokens=1000)

    def row_at(columns: int, *, shells: int):
        monkeypatch.setattr(
            "austere.tui.live.status.shutil.get_terminal_size", lambda fallback: terminal_size((columns, 24))
        )
        frontend = _frontend(shells=shells)
        frontend.apply_status(status)
        return "".join(fragment for _style, fragment in frontend._bottom_toolbar())

    assert "━" in row_at(52, shells=0)
    # Same terminal, same everything else: the chip costs the gauge its track.
    with_chip = row_at(52, shells=1)
    assert "1 shell" in with_chip
    assert "━" not in with_chip and "50%" in with_chip


# ── expanded panel ───────────────────────────────────────────────────────────


def test_only_the_open_group_renders(recording_console):
    frontend = _frontend(shells=1, subagents=1)

    _ChipNav(frontend, focused="shell")  # focused but closed
    assert frontend._chip_panel_rows() == []

    # The selected row carries the › marker; the task id rides the trailing
    # segments so the row can be matched against the model's own messages.
    _ChipNav(frontend, focused="shell", expanded="shell")
    assert _panel(frontend) == ["› ● Bash · npm run dev 0 · s0 · 30s"]

    _ChipNav(frontend, focused="subagent", expanded="subagent")
    assert _panel(frontend)[0].startswith("› ● Explore · brief 0")


def test_unselected_rows_keep_a_blank_gutter(recording_console):
    frontend = _frontend(shells=2)
    _ChipNav(frontend, focused="shell", expanded="shell", selected=1)

    rows = _panel(frontend)
    assert rows[0].startswith("  ● Bash · npm run dev 0")
    assert rows[1].startswith("› ● Bash · npm run dev 1")


def test_armed_kill_grows_the_confirm_hint_on_the_selected_row(recording_console):
    frontend = _frontend(shells=2)
    _ChipNav(frontend, focused="shell", expanded="shell", selected=1, confirm="s1")

    rows = _panel(frontend)
    assert rows[1].endswith("press x again to kill")
    # Only the armed row carries it; the confirmation is per task, not per panel.
    assert "press x again" not in rows[0]


def test_no_controller_means_no_panel(recording_console):
    # Headless / pre-prompt: expansion is keyboard state, and without a prompt
    # there is none.
    assert _frontend(shells=1, subagents=1)._chip_panel_rows() == []


def test_shell_panel_row_prefers_the_explanation(recording_console):
    # The command is already in the call block; a one-line row says why the
    # task is up. Without an explanation the command is still the fallback.
    frontend = _frontend()
    frontend.shell_rows_provider = lambda: (
        ShellTaskRow("s1", "npm run dev", 30.0, explanation="serve the docs site"),
        ShellTaskRow("s2", "pytest -q", 5.0),
    )
    _ChipNav(frontend, focused="shell", expanded="shell")

    rows = _panel(frontend)
    assert "serve the docs site" in rows[0]
    assert "npm run dev" not in rows[0]
    assert "pytest -q" in rows[1]


def test_shell_panel_clips_an_overlong_command(recording_console):
    recording_console.width = 40
    frontend = _frontend()
    frontend.shell_rows_provider = lambda: (ShellTaskRow("s1", "c" * 200, 30.0),)
    _ChipNav(frontend, focused="shell", expanded="shell")

    row = _panel(frontend)[0]
    # The exec region does not wrap: over-wide rows must clip themselves.
    assert len(row) <= 40
    # The clock and the task id survive; the command is what yields, like the
    # live tool tail.
    assert row.endswith("· 30s")
    assert " · s1 · " in row


# ── liveness ─────────────────────────────────────────────────────────────────


def test_background_tasks_keep_the_repaint_loop_alive_not_the_panel():
    # The chips tick whether or not anything is open, so the ticker's liveness
    # follows the tasks, never the panel.
    assert _frontend()._has_background_tasks() is False
    assert _frontend(shells=1)._has_background_tasks() is True
    assert _frontend(subagents=1)._has_background_tasks() is True


def test_repaint_slows_down_when_only_static_chips_are_on_screen():
    # A dev server can stay up for hours. With the panel closed the live
    # region holds nothing that moves, so the fast rate would burn ~7 repaints a
    # second on a row that only changes when the task finally exits.
    frontend = _frontend(shells=1)
    _ChipNav(frontend)
    assert frontend._tick_interval() == _IDLE_CHIP_TICK_SECONDS

    # Anything that animates puts it back: the open panel's pulse and clock…
    _ChipNav(frontend, focused="shell", expanded="shell")
    assert frontend._tick_interval() == _LIVE_TICK_SECONDS

    # …or a running turn's spinner and streaming tail.
    _ChipNav(frontend)
    frontend._turn_active = True
    assert frontend._tick_interval() == _LIVE_TICK_SECONDS


@pytest.mark.asyncio
async def test_the_last_task_finishing_gets_a_final_repaint():
    # The frame on screen when the loop condition goes false is the one that
    # still counted the task. Nothing else is guaranteed to repaint it away —
    # bash exit notifications defer for all of plan mode, and --no-auto-wake
    # removes the doorbell — so the ticker owes one repaint on its way out.
    frontend = _frontend()
    controller = _ChipNav(frontend)
    tasks = [ShellTaskRow("s1", "npm run dev", 5.0)]
    frontend.shell_rows_provider = lambda: tuple(tasks)
    frontend._begin_turn()
    ticker = frontend._turn_ticker
    frontend.reset_run_events()
    frontend._end_turn()

    controller.invalidated = 0
    tasks.clear()
    await asyncio.wait_for(ticker, timeout=3)
    assert controller.invalidated >= 1
    assert frontend._background_chips() == []


# ── keyboard navigation ──────────────────────────────────────────────────────


def _nav_controller(chips=("shell", "subagent")):
    return _controller(nav_chips=lambda: tuple(chips))


def test_down_takes_focus_only_when_prompt_toolkit_had_nowhere_to_go():
    controller = _nav_controller()

    # An empty box at the newest history entry: ↓ has nothing to move to.
    _press(controller, "down")
    assert _nav(controller) == ("shell", None)

    # Ctrl+J makes the draft multi-line; from its first line ↓ is still a cursor
    # move, and the focus must stay in the box. This is the whole point of
    # delegating to auto_down and only claiming the key when it was a no-op —
    # every case prompt_toolkit handles keeps being handled by prompt_toolkit.
    controller._blur_chip()
    controller._buffer.text = "first\nsecond"
    controller._buffer.cursor_position = 0
    _press(controller, "down")
    assert _nav(controller) == (None, None)
    assert controller._buffer.document.cursor_position_row == 1


def test_down_leaves_focus_in_the_box_while_a_draft_is_pending():
    # ↓ on the newest entry used to be a plain no-op, so a habitual press must
    # not silently make the NEXT Enter open a panel instead of sending the
    # message the user just typed.
    controller = _nav_controller()
    controller._buffer.text = "继续"
    controller._buffer.cursor_position = len(controller._buffer.text)

    _press(controller, "down")
    assert _nav(controller) == (None, None)

    # Both enter layers (open panel / close panel) are filtered out here…
    assert _active(controller, "c-m") == []
    controller._accept(controller._buffer)  # …so prompt_toolkit's accept runs
    assert controller.pending() == ["继续"]


@pytest.mark.asyncio
async def test_taking_chip_focus_disarms_the_exit_confirmation():
    # The confirmation hint takes the whole status row, hiding the chips. Focus
    # (and any panel Enter then opened) would sit on a row the user cannot see,
    # and the first Esc would go to the confirmation rather than to the chips.
    # ↓ onto a chip is a deliberate action with a visible effect, so it disarms
    # the confirmation the way Shift+Tab / Ctrl+L / paste already do.
    controller = _nav_controller()
    _press(controller, "c-c", event=_event("c-c"))
    assert controller._exit_confirm_active
    assert "shell" not in "".join(text for _style, text in controller._status_fragments())

    _press(controller, "down")
    assert controller._exit_confirm_active is False
    assert _nav(controller) == ("shell", None)
    # The row is back to showing chips, so the highlight has something to land on.
    assert controller._status_fragments() is not None


@pytest.mark.asyncio
async def test_plain_down_navigation_still_leaves_the_confirmation_armed():
    # Only the focus handoff disarms. Cursor motion alone stays "navigation
    # only", which is what the module's Ctrl+C rule says about the arrow keys.
    controller = _controller(nav_chips=lambda: ())
    _press(controller, "c-c", event=_event("c-c"))

    _press(controller, "down")
    assert controller._exit_confirm_active is True
    controller._disarm_exit_confirm()


def test_chip_focus_hides_the_input_caret():
    # prompt_toolkit's focus never leaves the buffer (the chips are our own
    # state layer), so without this the box keeps a blinking caret while
    # ←→/Enter drive the status row — which reads as "typing still lands here".
    controller = _nav_controller()
    caret_hidden = controller._app.layout.current_window.always_hide_cursor
    assert caret_hidden() is False

    _press(controller, "down")
    assert caret_hidden() is True

    # Leaving the chips — by Esc or by typing — puts the caret back.
    _press(controller, "escape")
    assert caret_hidden() is False


def test_down_is_spent_once_a_chip_is_focused():
    # ↓ is the way IN. Re-pressing it must not snap a ←/→ selection back to the
    # first chip, and must not disturb the buffer behind the status row either.
    controller = _nav_controller()
    _press(controller, "down")
    _press(controller, "right")
    assert _nav(controller) == ("subagent", None)

    _press(controller, "down")
    assert _nav(controller) == ("subagent", None)


def test_down_does_nothing_when_no_background_tasks_run():
    controller = _controller(nav_chips=lambda: ())
    _press(controller, "down")
    assert _nav(controller) == (None, None)


def test_left_and_right_move_the_chip_highlight_and_clamp_at_both_ends():
    # D7：所有列表型表面越界一律钳位。芯片列与面板的分组切换走的是
    # 同一份 chips 列表，只钳一边会让同一次 ←/→ 在开面板前后表现不同。
    controller = _nav_controller()
    _press(controller, "down")

    _press(controller, "right")
    assert _nav(controller)[0] == "subagent"
    _press(controller, "right")  # clamped at the last chip
    assert _nav(controller)[0] == "subagent"
    _press(controller, "left")
    assert _nav(controller)[0] == "shell"
    _press(controller, "left")  # clamped at the first chip
    assert _nav(controller)[0] == "shell"


def test_enter_opens_the_panel_and_enter_closes_it():
    # The panel is modal: Enter on a focused chip opens its group; while it is
    # open the enter key belongs to the panel layer and closes it again. Focus
    # survives the close so the user can reopen or arrow away.
    controller = _nav_controller()
    _press(controller, "down")

    _press(controller, "c-m")
    assert _nav(controller) == ("shell", "shell")
    _press(controller, "c-m")
    assert _nav(controller) == ("shell", None)


def test_escape_unwinds_one_layer_per_press():
    controller = _nav_controller()
    controller._submit("queued")
    _press(controller, "down")
    _press(controller, "c-m")

    # Innermost first: the open panel closes (focus survives)…
    _press(controller, "escape")
    assert _nav(controller) == ("shell", None)
    assert controller.pending() == ["queued"]
    # …then the chip focus releases, then the older meanings resume in their
    # original order.
    _press(controller, "escape")
    assert _nav(controller) == (None, None)
    assert controller.pending() == ["queued"]
    _press(controller, "escape")
    assert controller.pending() == []
    assert not controller.stop_event.is_set()
    _press(controller, "escape")
    assert controller.stop_event.is_set()


def test_double_escape_leaves_the_chips_instead_of_opening_rollback():
    controller = _nav_controller()
    _press(controller, "down")

    _bindings(controller)[("escape", "escape")].handler(_event())
    # First press releases focus, second is an ordinary idle Esc — and no
    # destructive screen was queued behind either.
    assert _nav(controller) == (None, None)
    assert controller.pending() == []
    assert controller.stop_event.is_set()


def test_double_escape_in_the_panel_only_closes_it():
    controller = _nav_controller()
    _press(controller, "down")
    _press(controller, "c-m")

    _bindings(controller)[("escape", "escape")].handler(_event())
    # Both presses were aimed at the panel: it closes, focus stays, and neither
    # a stop nor /rollback rides along.
    assert _nav(controller) == ("shell", None)
    assert controller.pending() == []
    assert not controller.stop_event.is_set()


def test_focus_and_open_panel_are_reconciled_when_a_group_finishes():
    chips = ["shell", "subagent"]
    controller = _controller(nav_chips=lambda: tuple(chips))
    _press(controller, "down")
    _press(controller, "c-m")
    assert _nav(controller) == ("shell", "shell")

    chips.remove("shell")  # the last background command exited
    assert _nav(controller) == (None, None)
    # And neither comes back when a later task re-adds the chip.
    chips.insert(0, "shell")
    assert _nav(controller) == (None, None)
