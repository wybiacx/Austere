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

    _press(controller, "escape")  # esc closes; enter opens the row's detail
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

    _press(controller, "escape")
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

    _press(controller, "c-i")
    state = controller.panel_state()
    assert (state.focused_chip, state.expanded_chip) == ("subagent", "subagent")
    assert state.selected_index == 0
    _press(controller, "c-i")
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
    _press(controller, "c-i")  # switching groups retracts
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


# ── 共享导航约定（D7） ───────────────────────────────────────────────────────


def _feed(controller, key: str) -> None:
    """把一次按键交给**真实的** `KeyProcessor` 裁决。

    `_press` 用的 `_active` 按 keys 元组精确相等筛选，`<any>` 吞噬层根本不进
    候选——那些用例只证明 handler 被调用时做对了事，证明不了它会被选中。这里
    不自己复刻库的选择规则（排序 → filter → eager 独占 → 取最后一个）：复刻一
    份就是第二处实现，库改规则时守卫会跟着一起判绿，正与
    `test_tui_structure._normalized_key_sequence`「归一化借库自己的 API」的
    纪律相反。范围是 app 级绑定——`<any>` 吞噬层与那些精确绑定都住在这里。
    """
    from prompt_toolkit.application.current import set_app
    from prompt_toolkit.key_binding.key_processor import KeyPress, KeyProcessor

    processor = KeyProcessor(controller._app.key_bindings)
    with set_app(controller._app):
        processor.feed(KeyPress(key))
        processor.process_keys()


@pytest.mark.asyncio
async def test_panel_keys_outrank_the_any_swallow_layer():
    # 面板的输入框是隐藏但仍持有焦点的，所以 `<any>` 层把一切按键吃掉。新绑的
    # hjkl 与 1-9 靠「精确绑定排在 <any> 之后、处理器取最后一个匹配」活着——
    # 那是库的实现细节，所以这里用真实处理器喂键、按可观察状态断言：给吞噬层
    # 加 eager 或库改排序规则时会当场报红，而不是静默吞键。
    # 异步：`x` 武装确认要挂 `call_later` 超时，需要运行中的事件循环。
    controller = _panel_controller({"shell": ["s0", "s1", "s2"], "subagent": ["a0"]})
    _open_panel(controller)

    _feed(controller, "j")
    assert _selection(controller) == 1
    _feed(controller, "k")
    assert _selection(controller) == 0
    _feed(controller, "3")
    assert _selection(controller) == 2
    _feed(controller, "l")
    assert controller.panel_state().detail_task_id == "s2"
    _feed(controller, "h")
    assert controller.panel_state().detail_task_id is None
    # Tab must also beat the library's own Tab (completion) defaults.
    from prompt_toolkit.keys import Keys

    _feed(controller, Keys.Tab)
    assert controller.panel_state().expanded_chip == "subagent"
    _feed(controller, Keys.Tab)
    assert controller.panel_state().expanded_chip == "shell"
    assert controller._buffer.text == ""

    _feed(controller, "3")
    _feed(controller, "x")
    assert _confirm(controller) == "s2"

    # 普通字母仍归吞噬层：面板期间没有第二个「打字」出口，隐藏的 buffer 必须
    # 保持空的（否则面板一关，用户就会看见自己「打」进去的那些导航键）。
    _feed(controller, "z")
    assert _selection(controller) == 2
    assert controller._buffer.text == ""


def _type(controller, keys: str) -> None:
    """按键交给 app **自己的** `key_processor`（app 绑定 + 控件绑定 + 库默认表）。

    与上面的 `_feed` 分开是有意的：`_feed` 只装 app 级注册表，因为它要证的是
    「面板层的精确绑定压得过 `<any>` 吞噬层」，那两者都住在 app 级。这里要证的
    反过来是「面板层缺席时，键落到**输入框**」——而 self-insert 来自 buffer 自己
    的绑定，缺了控件那一层就永远看不见它。
    """
    from prompt_toolkit.application.current import set_app
    from prompt_toolkit.key_binding.key_processor import KeyPress

    app = controller._app
    with set_app(app):
        for key in keys:
            app.key_processor.feed(KeyPress(key))
        app.key_processor.process_keys()


@pytest.mark.asyncio
async def test_chip_focus_leaves_letters_and_digits_to_the_input_buffer():
    # 不变量 9 的**边界条款**：`h j k l` 与 `1-9` 只落在**没有文本缓冲**的
    # 控件上。芯片聚焦时输入框仍然
    # 可见且持有焦点，所以同一批键必须原样落进 buffer——否则用户拿 `↓` 瞄一眼
    # 后台任务，再打一行字，就会发现自己少了几个字母。
    #
    # 走真实 `KeyProcessor` 而不是查绑定表：这里要证的正是「面板层那些绑定在
    # 这个状态下不参与裁决」，而裁决是库做的。
    controller = _panel_controller({"shell": ["s0", "s1", "s2"]})
    _press(controller, "down")  # 聚焦芯片，面板不开
    assert controller.panel_state().focused_chip == "shell"
    assert controller.panel_state().expanded_chip is None

    _type(controller, "jkhl2")

    assert controller._buffer.text == "jkhl2"
    # 一个也没有被当成导航：没开面板、没换分组、没选中行。
    assert controller.panel_state().expanded_chip is None
    assert controller.panel_state().selected_index == 0
    # 并且打字本身把焦点还给了输入框（`_on_text_changed` 的既有约定）——芯片
    # 只归 ←/→ 与 ↑/↓ 管，字母键连「留在芯片上」都不算。
    assert controller.panel_state().focused_chip is None


def test_panel_vim_keys_alias_the_arrows():
    controller = _panel_controller({"shell": ["s0", "s1"], "subagent": ["a0"]})
    _open_panel(controller)

    _press(controller, "j")
    assert _selection(controller) == 1
    _press(controller, "k")
    assert _selection(controller) == 0

    _press(controller, "l")  # like →: open the row's detail page
    assert controller.panel_state().detail_task_id == "s0"
    _press(controller, "h")  # like ←: back to the list
    assert controller.panel_state().detail_task_id is None
    _press(controller, "h")  # and out of the panel
    assert not controller._panel_open()


def test_panel_digits_jump_straight_to_a_row():
    controller = _panel_controller({"shell": ["s0", "s1", "s2"]})
    _open_panel(controller)

    _press(controller, "3")

    assert _selection(controller) == 2
    # 数字只落到选中：面板没有行级主动作（Enter 是面板级的关闭，kill 要 x×2），
    # 所以一个数字键永远离「杀掉一个任务」有两次按键之远。
    assert _confirm(controller) is None


def test_panel_digits_past_the_last_row_are_ignored():
    controller = _panel_controller({"shell": ["s0"]})
    _open_panel(controller)

    _press(controller, "5")

    assert _selection(controller) == 0


@pytest.mark.asyncio
async def test_panel_digit_retracts_an_armed_kill_like_any_other_move():
    # 已武装的确认是给「刚才那一行」的：数字跳行同 ↑↓ 一样把它收回。
    # 异步：武装确认要挂一个 `call_later` 超时，需要运行中的事件循环。
    controller = _panel_controller({"shell": ["s0", "s1"]})
    _open_panel(controller)
    _press(controller, "x")
    assert _confirm(controller) == "s0"

    _press(controller, "2")

    assert _confirm(controller) is None
    assert _selection(controller) == 1


def test_panel_tab_cycles_groups():
    # D55 是 D7 钳位规则的例外：Tab 是唯一的切组键且只向前，钳位会让它按一次
    # 就失效，所以在两组之间循环。
    controller = _panel_controller({"shell": ["s0"], "subagent": ["a0"]})
    _open_panel(controller)

    _press(controller, "c-i")
    assert controller.panel_state().expanded_chip == "subagent"
    _press(controller, "c-i")  # wraps back to the first group
    assert controller.panel_state().expanded_chip == "shell"


def test_panel_tab_with_one_group_does_nothing():
    controller = _panel_controller({"shell": ["s0", "s1"]})
    _open_panel(controller)
    _press(controller, "down")

    _press(controller, "c-i")

    state = controller.panel_state()
    assert (state.expanded_chip, state.selected_index) == ("shell", 1)
    assert controller._buffer.text == ""


def test_panel_left_closes_the_list_and_right_opens_the_detail():
    controller = _panel_controller({"shell": ["s0", "s1"], "subagent": ["a0"]})
    _open_panel(controller)
    _press(controller, "down")

    _press(controller, "right")
    assert controller.panel_state().detail_task_id == "s1"
    _press(controller, "right")  # the detail page is the deepest level
    assert controller.panel_state().detail_task_id == "s1"

    _press(controller, "left")
    state = controller.panel_state()
    assert (state.expanded_chip, state.detail_task_id) == ("shell", None)
    _press(controller, "left")
    state = controller.panel_state()
    # Closed like Esc closes it: focus stays on the chip.
    assert (state.expanded_chip, state.focused_chip) == (None, "shell")


@pytest.mark.asyncio
async def test_panel_left_retracts_an_armed_kill_and_goes_back_in_one_press():
    kills: list[tuple[str, str]] = []
    controller = _panel_controller({"shell": ["s0"]}, kills)
    _open_panel(controller)
    _press(controller, "x")
    assert _confirm(controller) == "s0"

    _press(controller, "left")

    assert _confirm(controller) is None
    assert not controller._panel_open()
    assert kills == []
