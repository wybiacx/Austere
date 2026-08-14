"""The modal background-task panel: input hand-off, row selection, and kill."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from austere.core.tools.flow.policy import PolicySet
from austere.tui.adapter import TerminalAdapter
from austere.tui.controls import input_app as input_app_module
from tests.helpers.tui_input_app import _active, _controller, _press


def _panel_controller(task_lists: dict[str, list[str]], kills: list[tuple[str, str]] | None = None):
    sink = kills if kills is not None else []
    return _controller(
        nav_chips=lambda: tuple(key for key, ids in task_lists.items() if ids),
        panel_task_ids=lambda key: tuple(task_lists.get(key, ())),
        request_kill=lambda key, task_id: sink.append((key, task_id)),
    )


def _open_panel(controller) -> None:
    _press(controller, "down")
    _press(controller, "c-m")


def _input_visible(controller) -> bool:
    from prompt_toolkit.layout import walk
    from prompt_toolkit.layout.containers import ConditionalContainer, Window
    from prompt_toolkit.layout.controls import BufferControl

    for container in walk(controller._app.layout.container, skip_hidden=False):
        if isinstance(container, ConditionalContainer):
            inner = walk(container.content, skip_hidden=False)
            if any(isinstance(c, Window) and isinstance(c.content, BufferControl) for c in inner):
                return bool(container.filter())
    raise AssertionError("input section not found")


def _selection(controller) -> int:
    return controller.panel_state().selected_index


def _confirm(controller) -> str | None:
    return controller.panel_state().kill_confirm_task_id


# ── modal hand-off ───────────────────────────────────────────────────────────


def test_open_panel_hides_the_input_box_and_close_restores_it():
    # One function at a time: the panel replaces the input sandwich for its
    # lifetime, through the same layout filter the keys read.
    controller = _panel_controller({"shell": ["s0"]})
    assert _input_visible(controller) is True

    _open_panel(controller)
    assert _input_visible(controller) is False

    _press(controller, "c-m")  # enter closes
    assert _input_visible(controller) is True


def test_the_last_task_finishing_closes_the_panel_and_restores_the_input():
    tasks = {"shell": ["s0"]}
    controller = _panel_controller(tasks)
    _open_panel(controller)
    assert _input_visible(controller) is False

    tasks["shell"].clear()  # the command exited on its own clock
    # The next read reconciles: panel closed, input back, no keystroke needed.
    assert _input_visible(controller) is True
    assert controller.panel_state().expanded_chip is None


def test_panel_swallows_typing_and_editing_keys():
    controller = _panel_controller({"shell": ["s0"]})
    _open_panel(controller)

    # The catch-all layer is armed and inert: a letter must not reach the
    # hidden buffer (prompt_toolkit's default self-insert is also an <any>
    # binding, and the app registry outranks it).
    [swallow] = _active(controller, "<any>")
    swallow.handler(SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None)))
    assert controller._buffer.text == ""
    # The text-inserting EXACT defaults outrank any <any> binding in
    # prompt_toolkit's match order, so bracketed paste (the terminal ⌘V
    # path) and the emacs yank each need their own panel-mode swallow —
    # without them a paste would type into the invisible buffer and pop out
    # when the panel closes.
    assert _active(controller, "<bracketed-paste>") != []
    assert _active(controller, "c-y") != []
    # Editing chords are filtered off the hidden buffer outright.
    assert _active(controller, "c-l") == []
    assert _active(controller, "c-j") == []
    assert _active(controller, "c-v") == []

    _press(controller, "c-m")
    # Closed again: the swallow layer is gone and editing chords return.
    assert _active(controller, "<any>") == []
    assert _active(controller, "<bracketed-paste>") == []
    assert _active(controller, "c-y") == []
    assert _active(controller, "c-l") != []


# ── row selection ────────────────────────────────────────────────────────────


def test_arrows_move_the_selection_with_clamping():
    controller = _panel_controller({"shell": ["a", "b", "c"]})
    _open_panel(controller)
    assert _selection(controller) == 0

    _press(controller, "up")  # clamped at the top
    assert _selection(controller) == 0
    _press(controller, "down")
    _press(controller, "down")
    assert _selection(controller) == 2
    _press(controller, "down")  # clamped at the bottom, no wraparound
    assert _selection(controller) == 2


def test_selection_clamps_when_the_list_shrinks():
    tasks = {"shell": ["a", "b", "c"]}
    controller = _panel_controller(tasks)
    _open_panel(controller)
    _press(controller, "down")
    _press(controller, "down")
    assert _selection(controller) == 2

    tasks["shell"] = ["a", "b"]
    assert _selection(controller) == 1


def test_switching_groups_moves_focus_and_resets_the_selection():
    controller = _panel_controller({"shell": ["a", "b"], "subagent": ["t0"]})
    _open_panel(controller)
    _press(controller, "down")
    assert _selection(controller) == 1

    _press(controller, "right")
    state = controller.panel_state()
    assert (state.focused_chip, state.expanded_chip) == ("subagent", "subagent")
    assert state.selected_index == 0
    _press(controller, "left")
    assert controller.panel_state().expanded_chip == "shell"


# ── kill confirmation ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_x_twice_fires_exactly_one_kill():
    kills: list[tuple[str, str]] = []
    controller = _panel_controller({"shell": ["a", "b"]}, kills)
    _open_panel(controller)
    _press(controller, "down")  # select "b"

    _press(controller, "x")
    assert _confirm(controller) == "b"
    assert kills == []

    _press(controller, "x")
    assert kills == [("shell", "b")]
    assert _confirm(controller) is None


@pytest.mark.asyncio
async def test_a_drifted_list_rearms_instead_of_killing_the_wrong_task():
    # Between the two presses the armed task finished and the list shifted:
    # the confirmation is keyed by task_id, so the second press re-arms on
    # whatever is selected NOW instead of killing it.
    kills: list[tuple[str, str]] = []
    tasks = {"shell": ["a", "b"]}
    controller = _panel_controller(tasks, kills)
    _open_panel(controller)

    _press(controller, "x")
    assert _confirm(controller) == "a"
    tasks["shell"] = ["b"]

    _press(controller, "x")
    assert kills == []
    assert _confirm(controller) == "b"


@pytest.mark.asyncio
async def test_moving_escape_and_switching_retract_an_armed_kill():
    kills: list[tuple[str, str]] = []
    controller = _panel_controller({"shell": ["a", "b"], "subagent": ["t0"]}, kills)
    _open_panel(controller)

    _press(controller, "x")
    _press(controller, "down")  # movement retracts
    assert _confirm(controller) is None

    _press(controller, "x")
    _press(controller, "escape")  # Esc retracts, one layer only: panel stays
    assert _confirm(controller) is None
    assert controller.panel_state().expanded_chip == "shell"

    _press(controller, "x")
    _press(controller, "right")  # switching groups retracts
    assert _confirm(controller) is None
    assert kills == []


@pytest.mark.asyncio
async def test_an_armed_kill_times_out_on_its_own(monkeypatch):
    monkeypatch.setattr(input_app_module, "KILL_CONFIRM_TIMEOUT", 0.01)
    kills: list[tuple[str, str]] = []
    controller = _panel_controller({"shell": ["a"]}, kills)
    _open_panel(controller)

    _press(controller, "x")
    assert _confirm(controller) == "a"
    await asyncio.sleep(0.05)
    assert _confirm(controller) is None
    assert kills == []


# ── adapter → session ────────────────────────────────────────────────────────


class _FakeSession:
    def __init__(
        self,
        status: str = "ok",
        message: str = "killed background task 'abc'",
        notice_expected: bool = True,
    ):
        self.calls: list[tuple[str, str]] = []
        self._result = SimpleNamespace(status=status, message=message, notice_expected=notice_expected)

    async def kill_background_task(self, kind: str, task_id: str):
        self.calls.append((kind, task_id))
        return self._result


@pytest.mark.asyncio
async def test_invoke_kill_calls_the_session_without_echoing_a_successful_kill(monkeypatch):
    """With a bubble promised (notice_expected), that bubble is the record —
    echoing the outcome here would say it twice."""
    frontend = TerminalAdapter(PolicySet())
    session = _FakeSession()
    frontend.session = session
    infos: list[str] = []
    errors: list[str] = []
    monkeypatch.setattr(frontend, "print_info", infos.append)
    monkeypatch.setattr(frontend, "print_error", errors.append)

    await frontend._invoke_kill("shell", "abc")

    assert session.calls == [("shell", "abc")]
    assert infos == []
    assert errors == []


@pytest.mark.asyncio
async def test_invoke_kill_echoes_a_successful_kill_without_a_promised_bubble(monkeypatch):
    """No promise (dropped notice, or --no-auto-wake leaving nothing to drain
    it) means the bubble may never come — the keypress must not go silent."""
    frontend = TerminalAdapter(PolicySet())
    frontend.session = _FakeSession(notice_expected=False)
    infos: list[str] = []
    errors: list[str] = []
    monkeypatch.setattr(frontend, "print_info", infos.append)
    monkeypatch.setattr(frontend, "print_error", errors.append)

    await frontend._invoke_kill("shell", "abc")

    assert infos == ["killed background task 'abc'"]
    assert errors == []


@pytest.mark.asyncio
async def test_invoke_kill_echoes_a_noop_outcome(monkeypatch):
    """No notice is stashed for an already-exited task, so no bubble will ever
    come: this echo is the only answer the keypress gets."""
    frontend = TerminalAdapter(PolicySet())
    frontend.session = _FakeSession(status="noop", message="task 'abc' already exited")
    infos: list[str] = []
    monkeypatch.setattr(frontend, "print_info", infos.append)

    await frontend._invoke_kill("shell", "abc")

    assert infos == ["task 'abc' already exited"]


@pytest.mark.asyncio
async def test_invoke_kill_reports_failures_without_raising(monkeypatch):
    frontend = TerminalAdapter(PolicySet())
    frontend.session = _FakeSession(status="error", message="kill failed: boom")
    errors: list[str] = []
    monkeypatch.setattr(frontend, "print_error", errors.append)

    await frontend._invoke_kill("subagent", "abc")

    assert errors == ["kill failed: boom"]


@pytest.mark.asyncio
async def test_request_kill_is_fire_and_forget():
    frontend = TerminalAdapter(PolicySet())
    session = _FakeSession()
    frontend.session = session

    frontend._request_kill("shell", "abc")  # returns immediately
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert session.calls == [("shell", "abc")]

    # No session (headless): a no-op, never a crash.
    frontend.session = None
    frontend._request_kill("shell", "abc")
