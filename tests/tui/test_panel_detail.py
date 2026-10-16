"""The background panel's detail page (D48): keys and views."""

from __future__ import annotations

import pytest

from austere.app.views import ShellTaskDetail, ShellTaskRow, SubagentPanelRow
from austere.core.tools.flow.policy import PolicySet
from austere.tui.adapter import TerminalAdapter
from tests.helpers.tui_input_app import _active, _ChipNavController, _controller, _press


def _panel_controller(task_lists: dict[str, list[str]], kills: list[tuple[str, str]] | None = None):
    sink = kills if kills is not None else []
    return _controller(
        nav_chips=lambda: tuple(key for key, ids in task_lists.items() if ids),
        panel_task_ids=lambda key: tuple(task_lists.get(key, ())),
        request_kill=lambda key, task_id: sink.append((key, task_id)),
    )


def _open_detail(controller, *, row: int = 0) -> None:
    _press(controller, "down")
    _press(controller, "c-m")  # open the group
    for _ in range(row):
        _press(controller, "down")
    _press(controller, "c-m")  # open the selected task


# ── keys ─────────────────────────────────────────────────────────────────────


def test_enter_opens_the_selected_task_and_rows_stay_put_inside():
    controller = _panel_controller({"shell": ["s0", "s1", "s2"]})
    _open_detail(controller, row=1)
    assert controller.panel_state().detail_task_id == "s1"

    # One task on the page: no rows to move between or jump to.
    for key in ("down", "up", "j", "k", "3"):
        _press(controller, key)
    state = controller.panel_state()
    assert (state.detail_task_id, state.selected_index) == ("s1", 1)


@pytest.mark.asyncio
async def test_escape_unwinds_confirm_then_detail_then_panel():
    controller = _panel_controller({"shell": ["s0"]})
    _open_detail(controller)
    _press(controller, "x")
    assert controller.panel_state().kill_confirm_task_id == "s0"

    _press(controller, "escape")
    assert controller.panel_state().kill_confirm_task_id is None
    assert controller.panel_state().detail_task_id == "s0"
    _press(controller, "escape")
    assert controller.panel_state().detail_task_id is None
    assert controller._panel_open()
    _press(controller, "escape")
    assert not controller._panel_open()


@pytest.mark.asyncio
async def test_x_on_the_detail_page_kills_that_task():
    kills: list[tuple[str, str]] = []
    controller = _panel_controller({"shell": ["s0", "s1"]}, kills)
    _open_detail(controller, row=1)
    _press(controller, "x")
    _press(controller, "x")
    assert kills == [("shell", "s1")]


def test_x_does_nothing_once_the_detail_task_has_ended():
    kills: list[tuple[str, str]] = []
    tasks = {"shell": ["s0", "s1"]}
    controller = _panel_controller(tasks, kills)
    _open_detail(controller, row=1)
    tasks["shell"].remove("s1")
    _press(controller, "x")
    _press(controller, "x")
    # Never re-aimed at whatever is selected in the list behind the page.
    assert kills == []
    assert controller.panel_state().kill_confirm_task_id is None


def test_switching_groups_leaves_the_detail_page():
    controller = _panel_controller({"shell": ["s0"], "subagent": ["t0"]})
    _open_detail(controller)
    _press(controller, "c-i")
    state = controller.panel_state()
    assert (state.expanded_chip, state.detail_task_id) == ("subagent", None)


def test_left_on_the_detail_page_returns_to_the_list():
    controller = _panel_controller({"shell": ["s0", "s1"]})
    _open_detail(controller, row=1)
    _press(controller, "left")
    state = controller.panel_state()
    assert (state.expanded_chip, state.detail_task_id, state.selected_index) == ("shell", None, 1)


def test_left_leaving_an_ended_group_closes_the_panel():
    tasks = {"shell": ["s0"]}
    controller = _panel_controller(tasks)
    _open_detail(controller)
    tasks["shell"].clear()
    _press(controller, "left")
    assert not controller._panel_open()


def test_the_page_outlives_its_task_and_its_group():
    # The user opened the page to watch this task; its end must not yank the
    # page away. Leaving it then finds the group gone and closes the panel.
    tasks = {"shell": ["s0"]}
    controller = _panel_controller(tasks)
    _open_detail(controller)
    tasks["shell"].clear()

    state = controller.panel_state()
    assert (state.expanded_chip, state.detail_task_id) == ("shell", "s0")
    _press(controller, "escape")
    assert not controller._panel_open()


# ── views ────────────────────────────────────────────────────────────────────


def _text(fragments) -> str:
    return "".join(text for _style, text in fragments)


def _detail(**overrides) -> ShellTaskDetail:
    values = {
        "task_id": "b8bb766dc4b2",
        "command": "uv run pytest -q",
        "elapsed_seconds": 12.0,
        "lines": ("collected 3 items", "3 passed"),
        "exit_code": None,
        "explanation": "run the tests",
    }
    values.update(overrides)
    return ShellTaskDetail(**values)


def _shell_frontend(provider) -> TerminalAdapter:
    frontend = TerminalAdapter(PolicySet())
    frontend.shell_rows_provider = lambda: (ShellTaskRow("b8bb766dc4b2", "uv run pytest -q", 12.0, "run the tests"),)
    frontend.shell_detail_provider = provider
    frontend._controller = _ChipNavController("shell", "shell", detail="b8bb766dc4b2")
    return frontend


def _rows(view, width: int = 60) -> list[str]:
    header = [_text(row).rstrip() for row in view.header(width)]
    body = [_text(row).rstrip() for block in view.blocks(width) for row in block.rows]
    return header + body


def test_running_shell_detail_shows_command_task_and_log_tail():
    view = _shell_frontend(lambda task_id: _detail())._background_panel()
    assert _text(view.title) == "run the tests · running · 12s"
    assert view.legend == (("x", "kill"), ("← / esc", "back"))
    rows = _rows(view)
    assert rows[0] == "command  uv run pytest -q"
    assert rows[1] == "   task  b8bb766dc4b2"
    assert rows[2] == ""
    assert rows[3:] == ["  collected 3 items", "  3 passed"]
    # The newest line is what the viewport keeps in view.
    assert view.selected == 1
    assert view.tall


def test_exited_shell_detail_names_the_exit_code_and_drops_kill():
    view = _shell_frontend(lambda task_id: _detail(exit_code=1))._background_panel()
    assert _text(view.title) == "run the tests · exit 1"
    assert view.legend == (("← / esc", "back"),)


def test_a_task_the_registry_dropped_keeps_its_last_snapshot():
    snapshots = [_detail()]
    frontend = _shell_frontend(lambda task_id: snapshots[0] if snapshots else None)
    assert "running" in _text(frontend._background_panel().title)

    snapshots.clear()  # killed, or drained by the agent: popped from the registry
    view = frontend._background_panel()
    assert _text(view.title) == "run the tests · ended"
    assert _rows(view)[-1] == "  3 passed"
    assert view.legend == (("← / esc", "back"),)


def _wired(tasks: dict[str, list[str]]):
    """A real prompt controller wired to a real adapter over a mutable registry."""
    frontend = TerminalAdapter(PolicySet())
    frontend.shell_rows_provider = lambda: tuple(ShellTaskRow(t, "uv run pytest -q", 12.0, t) for t in tasks["shell"])
    frontend.shell_detail_provider = lambda task_id: (
        _detail(task_id=task_id, explanation=task_id) if task_id in tasks["shell"] else None
    )
    controller = _controller(
        nav_chips=lambda: tuple(key for key, ids in tasks.items() if ids),
        panel_task_ids=lambda key: tuple(tasks.get(key, ())),
        background_panel=frontend._background_panel,
        open_task_detail=frontend._open_task_detail,
    )
    frontend._controller = controller
    return frontend, controller


def test_a_task_gone_before_its_page_opens_gives_the_input_back():
    # The last task leaves the registry between the list frame and the Enter:
    # there is no snapshot to show, so no page opens and the empty group closes
    # — the input box must not vanish with no panel in its place.
    tasks = {"shell": ["s0"]}
    frontend, controller = _wired(tasks)
    _press(controller, "down")
    _press(controller, "c-m")  # open the group
    frontend.shell_detail_provider = lambda task_id: None  # drained, not yet off the list
    _press(controller, "c-m")
    tasks["shell"].clear()

    state = controller.panel_state()
    assert (state.expanded_chip, state.detail_task_id) == (None, None)
    assert not controller._panel_open()
    assert [b.handler.__name__ for b in _active(controller, "<any>")] != ["_panel_swallow"]


def test_a_task_gone_before_its_page_opens_leaves_the_list_up():
    tasks = {"shell": ["s0", "s1"]}
    frontend, controller = _wired(tasks)
    _press(controller, "down")
    _press(controller, "c-m")
    frontend.shell_detail_provider = lambda task_id: None if task_id == "s0" else _detail(task_id=task_id)
    _press(controller, "c-m")  # s0 is selected but already drained
    state = controller.panel_state()
    assert (state.expanded_chip, state.detail_task_id) == ("shell", None)
    assert frontend._background_panel() is not None


def test_the_snapshot_is_taken_when_the_page_opens():
    # Opened, then the task leaves the registry before the first frame: the
    # page still has the snapshot taken at open time.
    tasks = {"shell": ["s0"]}
    frontend, controller = _wired(tasks)
    _press(controller, "down")
    _press(controller, "c-m")
    _press(controller, "c-m")
    tasks["shell"].clear()

    assert controller.panel_state().detail_task_id == "s0"
    view = frontend._background_panel()
    assert _text(view.title) == "s0 · ended"


def test_empty_log_says_so():
    view = _shell_frontend(lambda task_id: _detail(lines=()))._background_panel()
    assert _rows(view)[-1] == "  no output yet"


@pytest.mark.parametrize("width", [80, 40, 30])
def test_armed_kill_confirmation_survives_a_long_label(width):
    from austere.tui.controls.frame import top_border
    from austere.tui.live.panels import shell_detail_view, subagent_detail_view

    label = "run the full integration suite against the staging database and collect coverage"
    views = (
        shell_detail_view(_detail(explanation=label), gone=False, armed=True),
        subagent_detail_view(SubagentPanelRow("t1", "running", label, "", 12.0, tool_calls=3), gone=False, armed=True),
    )
    for view in views:
        # The confirmation leads the details, so a narrow frame clips the
        # state, never the warning that the next x kills.
        assert _text(view.title).startswith(f"{label} · press x again to kill · running")
        mode = "box" if width >= 40 else "title"
        assert "press x again to kill" in _text(top_border(width, view.title, mode=mode, border=""))


def test_subagent_detail_lists_recent_actions_in_the_main_agent_grammar():
    frontend = TerminalAdapter(PolicySet())
    frontend.subagent_rows_provider = lambda: (
        SubagentPanelRow(
            "t1",
            "completed",
            "map path handling",
            "finished: completed",
            41.0,
            tool_calls=2,
            recent_actions=('→ read_file({"file_path": "paths.py"})', "finished: completed"),
        ),
    )
    frontend._controller = _ChipNavController("subagent", "subagent", detail="t1")
    view = frontend._background_panel()
    assert _text(view.title) == "map path handling · completed · 2 tools · 41s"
    assert view.legend == (("← / esc", "back"),)
    rows = _rows(view)
    assert rows[0] == "brief  map path handling"
    assert rows[3:] == ["  ⎿ Reading · paths.py", "  ⎿ finished: completed"]
