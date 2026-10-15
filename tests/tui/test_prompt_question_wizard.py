from __future__ import annotations

import asyncio
import threading
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from prompt_toolkit.application.current import set_app
from prompt_toolkit.input import DummyInput
from prompt_toolkit.input.defaults import create_pipe_input
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout.mouse_handlers import MouseHandlers
from prompt_toolkit.layout.screen import Screen, WritePosition
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.output.base import Size

from austere.tui import messages
from austere.tui.clipboard import ClipboardContent
from austere.tui.controls import build_question_wizard_app, run_question_wizard_fallback
from austere.tui.theme import GLYPHS

# ── ask_user_question live wizard ────────────────────────────────────────────


_WIZARD_VIEW = [
    {"title": "Risk?", "why": "", "multiple": False, "options": [("low", "Low"), ("fast", "Fast")]},
    {"title": "Verify?", "why": "ctx", "multiple": True, "options": [("unit", "Unit"), ("integ", "Integ")]},
]


async def _drive_wizard(view, keys: str):
    with create_pipe_input() as inp:
        inp.send_text(keys)
        app = build_question_wizard_app(view, input=inp, output=DummyOutput())
        return await asyncio.wait_for(app.run_async(), timeout=5)


def _wizard_lines(app):
    return "".join(t for _s, t in app.layout.container.content.text()).split("\n")


class _SizedDummyOutput(DummyOutput):
    def __init__(self, columns: int, rows: int = 40):
        self._size = Size(rows=rows, columns=columns)

    def get_size(self) -> Size:
        return self._size


def _build_sized_wizard(view, *, columns: int, rows: int = 40):
    output = _SizedDummyOutput(columns, rows)
    return build_question_wizard_app(view, input=DummyInput(), output=output)


def _render_wizard_app(app, *, columns: int, rows: int, trim_right: bool = True) -> list[str]:
    window = app.layout.container
    app.render_counter += 1
    with set_app(app):
        screen = Screen()
        window.write_to_screen(
            screen,
            MouseHandlers(),
            WritePosition(xpos=0, ypos=0, width=columns, height=rows),
            parent_style="",
            erase_bg=False,
            z_index=None,
        )
    lines = ["".join(screen.data_buffer[y][x].char for x in range(columns)) for y in range(rows)]
    return [line.rstrip() for line in lines] if trim_right else lines


def _render_wizard_lines(
    view,
    *,
    columns: int,
    rows: int = 40,
    trim_right: bool = True,
) -> list[str]:
    app = _build_sized_wizard(view, columns=columns, rows=rows)
    return _render_wizard_app(app, columns=columns, rows=rows, trim_right=trim_right)


def test_wizard_renders_rule_progress_title_and_neutral_styles():
    app = build_question_wizard_app(_WIZARD_VIEW, input=DummyInput(), output=DummyOutput())
    fragments = app.layout.container.content.text()
    text = "".join(fragment for _style, fragment in fragments)
    styles = {style for style, _text in fragments}
    # Progress dots + count on the left, the Submit affordance on the right, the
    # free-text row, and question switching are all present.
    # 进度点用 wizard 专用字形对，● 不再出现在 wizard 里（块头单义）。
    assert GLYPHS["wizard_step_current"] in text and GLYPHS["wizard_step"] in text
    assert "●" not in text
    assert "1/2" in text
    assert "Risk?" in text
    assert "your own answer" in text
    assert "submit" in text
    assert "←→ switch" in text
    # Plain gray/white palette only — the rule plus wizard.* classes, nothing
    # from the accent (menu.*) menu.
    allowed = {"", "[SetCursorPosition]", "class:rule"} | {
        f"class:wizard.{name}" for name in ("active", "item", "title", "hint")
    }
    assert styles <= allowed


def test_wizard_wraps_long_cjk_question_reason_and_option_at_narrow_width():
    view = [
        {
            "title": "Windows Terminal 无法应用 `Ctrl+V`，请选择完整交互方案尾部标题",
            "why": "这决定是否修改终端配置，以及是否保留快捷键兼容说明尾部原因",
            "multiple": False,
            "options": [
                ("recommended", "推荐新增 `Ctrl+Alt+V` 读取剪贴板图片并保留现有绑定尾部选项"),
                ("keep", "保留现状"),
            ],
        }
    ]

    lines = _render_wizard_lines(view, columns=36)

    # 折行点落在哪由宽度决定，标记串可能正好被切开（选项行的文本列是 9，`尾`
    # 与 `部选项` 分属两行），所以「内容有没有活下来」在去掉换行与续行缩进的串
    # 上判，「缩进对不对」才逐行判。
    unwrapped = "".join(line.lstrip() for line in lines)
    assert "尾部标题" in unwrapped
    assert "尾部原因" in unwrapped
    assert "尾部选项" in unwrapped
    title_tail = next(line for line in lines if "尾部标题" in line)
    assert title_tail.startswith("  ") and not title_tail.startswith("    ")
    # why 的续行守 gutter（4 列）；选项的续行挂在自己文本列下（光标槽 4 + 编号
    # 与 mark 5 = 9），不回 gutter——D32。
    assert next(line for line in lines if "尾部原因" in line).startswith("    ")
    option_tail = next(line for line in lines if "部选项" in line)
    assert option_tail.startswith(" " * 9) and option_tail[9] != " "


def test_wizard_clamps_why_to_four_visual_lines_with_ellipsis():
    view = [
        {
            "title": "Q",
            "why": "reason " * 50 + "WHY_END",
            "multiple": False,
            "options": [("a", "A"), ("b", "B")],
        }
    ]

    lines = _render_wizard_lines(view, columns=36, rows=12)
    title_row = lines.index("  Q")

    assert lines[title_row + 1].startswith("    reason")
    assert lines[title_row + 4].endswith("…")
    assert lines[title_row + 5] == ""
    assert "WHY_END" not in "\n".join(lines)


def test_wizard_scrolls_wrapped_active_option_and_custom_row_into_view():
    long_label = (
        "这是一个足够长的选项文本，用于制造多行软换行并确认活动选项能够滚入可视区域。"
        "继续增加长度，确保所有选项加起来会溢出终端高度。"
    )
    view = [
        {
            "title": "请选择一个选项",
            "why": "这是一段较长的说明，用于增加内容高度并触发受限终端的垂直滚动。",
            "multiple": False,
            "options": [(str(index), f"{long_label} 第{index}项尾部") for index in range(1, 5)],
        }
    ]
    app = _build_sized_wizard(view, columns=36, rows=24)
    kb = {binding.keys: binding for binding in app.key_bindings.bindings}
    ev = SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None))

    for _ in range(3):
        kb[("down",)].handler(ev)
    lines = _render_wizard_app(app, columns=36, rows=24)

    assert app.layout.container.vertical_scroll > 0
    # 保证的是「活动行被滚进视野」而不是「整条选项都装得下」：锚点
    # （`_marker` 的 [SetCursorPosition]）在行**首**，prompt_toolkit 只滚到让
    # 那一格可见为止。一条比剩余视野还高的选项因此露头不露尾——从头读起是对的，
    # 反过来锚在行尾会把开头顶出去。D32 把续行缩进从 4 改到文本列后每条更高，
    # 这个断言从「尾巴可见」收到「头可见且认得出是哪条」。
    active = next(line for line in lines if "›  4 ○" in line)
    assert active.endswith("这是一个足够长的选项文本，")

    kb[("down",)].handler(ev)
    lines = _render_wizard_app(app, columns=36, rows=24)
    # 自定义行空着 mark 那一列（它不是选项组的一员），所以文本列与上面的
    # `›  4 ○ …` 对齐——两个空格不是笔误。
    assert any("›  5   your own answer" in line for line in lines)

    for _ in range(4):
        kb[("up",)].handler(ev)
    lines = _render_wizard_app(app, columns=36, rows=24)
    assert any("›  1 ○" in line for line in lines)


def test_wizard_scrolls_multi_select_next_row_into_view():
    long_label = "多选项包含足够长的中文说明，需要经过多次软换行才能完整展示。" * 2
    view = [
        {
            "title": "请选择多个选项",
            "why": "验证下一题操作行不会落在受限窗口之外。",
            "multiple": True,
            "options": [(str(index), f"{long_label} 第{index}项") for index in range(1, 5)],
        }
    ]
    app = _build_sized_wizard(view, columns=36, rows=24)
    kb = {binding.keys: binding for binding in app.key_bindings.bindings}
    ev = SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None))

    for _ in range(5):
        kb[("down",)].handler(ev)
    lines = _render_wizard_app(app, columns=36, rows=24)

    assert app.layout.container.vertical_scroll > 0
    assert any("›  6 next" in line for line in lines)


def test_wizard_top_rule_spans_the_whole_row():
    # D31：顶线是 live region 的**边界**，封满整行——与常驻输入框上下那两条
    # （input_app 的 `Window(char=…)`）同族。2 列边距是 transcript 正文的，
    # 边界线不守它，否则同一种线在屏上有两种写法。
    rule = _render_wizard_lines(_WIZARD_VIEW, columns=80, trim_right=False)[0]
    assert rule == "─" * 80


def test_wizard_submit_clamps_titles_and_anchors_unanswered_warning():
    view = [
        {
            "title": "Long question title " * 8 + str(index),
            "why": "",
            "multiple": False,
            "options": [("a", "A"), ("b", "B")],
        }
        for index in range(4)
    ]
    app = _build_sized_wizard(view, columns=36, rows=12)
    handlers = {binding.handler.__name__: binding.handler for binding in app.key_bindings.bindings}
    ev = SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None))

    for _ in range(4):
        handlers["_next"](ev)
    handlers["_confirm"](ev)
    lines = _render_wizard_app(app, columns=36, rows=12)

    question_lines = [line for line in lines if any(line.startswith(f"  ○ {index}. ") for index in range(1, 5))]
    assert len(question_lines) == 4
    assert all(line.endswith("…") for line in question_lines)
    assert any("question 1 is still unanswered" in line for line in lines)


def test_wizard_long_custom_input_keeps_end_and_cursor_visible():
    view = [{"title": "Q", "why": "", "multiple": False, "options": [("a", "A"), ("b", "B")]}]
    app = _build_sized_wizard(view, columns=36, rows=12)
    handlers = {binding.handler.__name__: binding.handler for binding in app.key_bindings.bindings}
    ev = SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None))
    digit_three = next(binding for binding in app.key_bindings.bindings if binding.keys == ("3",))
    digit_three.handler(ev)

    for char in "x" * 500 + "INPUT_END":
        handlers["_type"](SimpleNamespace(app=ev.app, data=char))
    lines = _render_wizard_app(app, columns=36, rows=12)
    text = "\n".join(lines)

    assert "INPUT_END" in text
    assert "▌" in text
    assert text.index("INPUT_END") < text.index("▌")


def test_wizard_submit_step_pins_submit_right_and_lists_questions():
    app = build_question_wizard_app(_WIZARD_VIEW, input=DummyInput(), output=DummyOutput())
    handlers = {binding.handler.__name__: binding.handler for binding in app.key_bindings.bindings}
    ev = SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None))
    handlers["_next"](ev)
    handlers["_next"](ev)  # step past both questions onto the submit step
    lines = _wizard_lines(app)
    progress = lines[1]  # line 0 is the rule; the progress row sits right below
    # Submit sits at the far right of the progress row (lots of padding).
    assert progress.rstrip().endswith("submit")
    assert progress.index("submit") > 40
    assert "review and submit" in "\n".join(lines)
    assert "1. Risk?" in "\n".join(lines) and "2. Verify?" in "\n".join(lines)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("keys", "picked"),
    [
        # A number pick advances to the submit step; Enter there finishes.
        ("1\r", "a"),
        # ↓ highlights the second option; Enter picks it AND advances; a second Enter finishes.
        ("\x1b[B\r\r", "b"),
    ],
    ids=["number", "arrows-then-enter"],
)
async def test_wizard_single_select_picks_and_auto_advances(keys, picked):
    single = [{"title": "Pick", "why": "", "multiple": False, "options": [("a", "A"), ("b", "B")]}]
    assert await _drive_wizard(single, keys) == [([picked], "")]


@pytest.mark.asyncio
async def test_wizard_left_right_switch_questions_and_preserve_answers():
    # q1 digit 1 selects "low" and auto-advances to q2 (multi); digit 1 checks
    # "unit"; → to the submit step; Enter finishes. Both answers preserved.
    assert await _drive_wizard(_WIZARD_VIEW, "11\x1b[C\r") == [(["low"], ""), (["unit"], "")]


@pytest.mark.asyncio
async def test_wizard_multi_next_row_advances_via_enter():
    multi = [{"title": "V", "why": "", "multiple": True, "options": [("unit", "U"), ("integ", "I")]}]
    # digit 1 toggles "unit"; the "next" row (digit 4) advances to submit; Enter
    # finishes. Enter never advances a multi question except on that row.
    assert await _drive_wizard(multi, "14\r") == [(["unit"], "")]
    # ↓×3 lands on the next row, Enter advances, Enter submits.
    assert await _drive_wizard(multi, "1\x1b[B\x1b[B\x1b[B\r\r") == [(["unit"], "")]


@pytest.mark.asyncio
async def test_wizard_submit_blocked_until_all_answered():
    view = [
        {"title": "A?", "why": "", "multiple": True, "options": [("x", "X"), ("y", "Y")]},
        {"title": "B?", "why": "", "multiple": True, "options": [("p", "P"), ("q", "Q")]},
    ]
    # → → to submit and Enter is blocked (both empty). ← ← back to q1, check x,
    # → q2 check p, → submit, Enter → done.
    keys = "\x1b[C\x1b[C\r\x1b[D\x1b[D1\x1b[C1\x1b[C\r"
    assert await _drive_wizard(view, keys) == [(["x"], ""), (["p"], "")]


@pytest.mark.asyncio
async def test_wizard_inline_custom_text_becomes_the_answer():
    single = [{"title": "Pick", "why": "", "multiple": False, "options": [("a", "A"), ("b", "B")]}]
    # "3" opens the inline editor; Enter commits the single-select custom answer
    # and advances directly to submit, where the second Enter finishes.
    assert await _drive_wizard(single, "3note here\r\r") == [([], "note here")]


@pytest.mark.asyncio
async def test_wizard_single_custom_answer_advances_to_next_question():
    view = [
        {"title": "First", "why": "", "multiple": False, "options": [("a", "A"), ("b", "B")]},
        {"title": "Second", "why": "", "multiple": False, "options": [("x", "X"), ("y", "Y")]},
    ]

    assert await _drive_wizard(view, "3note\r1\r") == [([], "note"), (["x"], "")]


@pytest.mark.asyncio
async def test_wizard_custom_input_supports_cursor_movement_and_insertion():
    single = [{"title": "Pick", "why": "", "multiple": False, "options": [("a", "A"), ("b", "B")]}]
    keys = "3abcd\x1b[D\x1b[DX\r\r"

    assert await _drive_wizard(single, keys) == [([], "abXcd")]


@pytest.mark.asyncio
async def test_wizard_single_select_and_custom_are_mutually_exclusive():
    single = [{"title": "Pick", "why": "", "multiple": False, "options": [("a", "A"), ("b", "B")]}]
    # Pick 'a' (auto-advances to submit), ← back, ↓↓ to the custom row, type
    # "note", commit auto-advances to submit, Enter — custom replaces the pick.
    assert await _drive_wizard(single, "1\x1b[D\x1b[B\x1b[B\rnote\r\r") == [([], "note")]
    # Reverse order: custom auto-advances, then return and pick 'a' — the pick
    # wins and clears custom text, so the question never returns both.
    assert await _drive_wizard(single, "\x1b[B\x1b[B\rnote\r\x1b[D1\r") == [(["a"], "")]


@pytest.mark.asyncio
async def test_wizard_multi_select_keeps_option_and_custom_together():
    multi = [{"title": "V", "why": "", "multiple": True, "options": [("u", "U"), ("i", "I")]}]
    # Multi-select custom is additive — the option AND the custom both return.
    assert await _drive_wizard(multi, "1\x1b[B\x1b[B\rx\r\x1b[B\r\r") == [(["u"], "x")]


def test_wizard_inline_editor_stays_on_the_custom_row():
    view = [{"title": "Q", "why": "", "multiple": False, "options": [("a", "A"), ("b", "B")]}]
    app = build_question_wizard_app(view, input=DummyInput(), output=DummyOutput())
    kb = {binding.keys: binding for binding in app.key_bindings.bindings}
    ev = SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None))
    kb[("3",)].handler(ev)  # open the editor on the custom row
    for ch in "note":
        kb[(Keys.Any,)].handler(SimpleNamespace(app=ev.app, data=ch))
    # The typed text edits in place on the "your own answer" row itself — there is
    # no separate editor line below it.
    row = next(line for line in _wizard_lines(app) if "your own answer" in line)
    assert "note▌" in row


@pytest.mark.asyncio
async def test_wizard_cancel_returns_none():
    single = [{"title": "Pick", "why": "", "multiple": False, "options": [("a", "A"), ("b", "B")]}]
    assert await _drive_wizard(single, "\x03") is None


# ── 共享导航约定（D7） ───────────────────────────────────────────────────────


def _wizard_app():
    return build_question_wizard_app(_WIZARD_VIEW, input=DummyInput(), output=DummyOutput())


def _wizard_keys(app):
    kb = {binding.keys: binding.handler for binding in app.key_bindings.bindings}
    handlers = {binding.handler.__name__: binding.handler for binding in app.key_bindings.bindings}
    return kb, handlers, SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None))


def test_wizard_vim_keys_share_the_arrow_handlers():
    # 子集而不是相等：←→ 在内联编辑器里还多一层 `is_editing` 绑定（移动插入
    # 光标），而字母键在那一层是要被打进输入的，故意不绑。
    app = _wizard_app()

    def _handlers_for(key: str) -> list:
        return [binding.handler for binding in app.key_bindings.bindings if binding.keys == (key,)]

    for vim, arrow in (("k", "up"), ("j", "down"), ("h", "left"), ("l", "right")):
        vim_handlers = _handlers_for(vim)
        assert vim_handlers and set(vim_handlers) <= set(_handlers_for(arrow))


def test_wizard_clamps_the_option_cursor_at_both_ends():
    # D7：越界钳位。第一题有 2 个选项 + 自定义输入行，共 3 行。
    app = _wizard_app()
    kb, _handlers, ev = _wizard_keys(app)

    kb[("up",)](ev)  # already on the first row
    assert any("›  1 ○ Low" in line for line in _wizard_lines(app))

    for _ in range(5):
        kb[("down",)](ev)
    assert any("›  3   your own answer" in line for line in _wizard_lines(app))


def test_wizard_clamps_question_steps_instead_of_wrapping():
    # 题目与提交步是一条有序流水线：从第一题左键环绕到「提交」，会把「回去改
    # 上一题」变成「跳到交卷」。
    app = _wizard_app()
    _kb, handlers, ev = _wizard_keys(app)

    handlers["_prev"](ev)
    assert "1/2" in "\n".join(_wizard_lines(app))

    for _ in range(4):  # two questions then the submit step, and no further
        handlers["_next"](ev)
    assert "review and submit" in "\n".join(_wizard_lines(app))
    handlers["_next"](ev)
    assert "review and submit" in "\n".join(_wizard_lines(app))


def test_space_toggles_a_multi_select_option():
    app = _wizard_app()
    _kb, handlers, ev = _wizard_keys(app)

    handlers["_next"](ev)  # question 2 is the multi-select one
    handlers["_toggle"](ev)

    assert any("☑ Unit" in line for line in _wizard_lines(app))


def test_space_does_nothing_on_a_single_select_question():
    # 共享 Space 约定：只在多选表切换勾选。空格是滚屏的肌肉记忆键，在单选
    # 题上等同 Enter 会把一次误触变成一次选定并翻页。
    app = _wizard_app()
    _kb, handlers, ev = _wizard_keys(app)

    handlers["_toggle"](ev)

    lines = _wizard_lines(app)
    assert not any("◉" in line for line in lines)  # nothing picked
    assert "1/2" in "\n".join(lines)  # and it did not advance


def test_space_does_not_open_the_custom_editor():
    app = _wizard_app()
    kb, handlers, ev = _wizard_keys(app)

    for _ in range(2):  # walk onto the custom-input row of question 1
        kb[("down",)](ev)
    handlers["_toggle"](ev)

    assert "your own answer: " not in "\n".join(_wizard_lines(app))


# ── 内联编辑器的能力与键位（D26） ────────────────────────────────────────────
#
# 文本模型自身在 tests/tui/test_inline_editor.py；这里只管「按下去有没有到达
# 它」。驱动一律走真实的 `KeyProcessor`——编辑态的绑定与 `<any>` 输入层是靠库的
# 「精确绑定排在 Any 之后、取最后一个匹配」共存的，直接调 handler 证明不了一个
# 键会被选中，而内联编辑器那批绑定动的正是 eager。全部 async：`process_keys`
# 末尾无条件启动
# flush 超时协程，那需要一个运行中的事件循环。


def _feed(app, *keys) -> None:
    """按键交给 app **自己的** `key_processor`。`Keys` 成员原样喂，字符串按字符展开。

    用 `app.key_processor` 而不是自建一个 `KeyProcessor(app.key_bindings)`：运行期
    的 Application 走的是 `_CombinedRegistry`（app 绑定 + 控件绑定 + 库的默认表），
    而内联编辑器那批绑定动的正是 eager 与匹配顺序——拿一份缺了默认表的注册表去
    验，验的就不是上线时那张。

    控制键必须写成 `Keys.ControlW` 而不是 `"\\x17"`：把原始字节变成 `Keys` 是
    vt100 解析器的活，这里绕过了它，喂字面量只会撞上 `Keys.Any`。
    """
    from prompt_toolkit.key_binding.key_processor import KeyPress

    with set_app(app):
        for item in keys:
            for key in [item] if isinstance(item, Keys) else item:
                app.key_processor.feed(KeyPress(key))
        app.key_processor.process_keys()


def _feed_paste(app, data: str) -> None:
    from prompt_toolkit.key_binding.key_processor import KeyPress

    with set_app(app):
        app.key_processor.feed(KeyPress(Keys.BracketedPaste, data=data))
        app.key_processor.process_keys()


@asynccontextmanager
async def _editing_app(view: list[dict] | None = None, text: str = ""):
    """打开自定义行的编辑器并键入 `text`，退出时收掉挂着的 flush 超时任务。"""
    single = [{"title": "Pick", "why": "", "multiple": False, "options": [("a", "A"), ("b", "B")]}]
    app = build_question_wizard_app(view or single, input=DummyInput(), output=DummyOutput())
    _feed(app, "3", text)
    try:
        yield app
    finally:
        await app.cancel_and_wait_for_background_tasks()


def _editing_row(app) -> str:
    return next(line for line in _wizard_lines(app) if GLYPHS["caret"] in line)


async def _settle(predicate, timeout: float = 2.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        assert loop.time() < deadline, "the async key handler never finished"
        await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_editor_home_end_and_word_keys_reach_the_text_model():
    async with _editing_app(text="roll back first") as app:
        _feed(app, Keys.Home)
        assert _editing_row(app).endswith(f"{GLYPHS['caret']}roll back first")

        _feed(app, Keys.End, Keys.Escape, "b")  # End, then Alt+B
        assert _editing_row(app).endswith(f"{GLYPHS['caret']}first")

        _feed(app, Keys.ControlW)
        assert _editing_row(app).endswith(f"roll {GLYPHS['caret']}first")

        _feed(app, Keys.ControlK)
        assert _editing_row(app).endswith(f"roll {GLYPHS['caret']}")


@pytest.mark.asyncio
async def test_editor_alt_prefixed_keys_are_not_swallowed_by_the_any_layer():
    # `escape` 与 `Keys.Any` 去掉 eager 之前，`escape b` 的第一个键会被独占裁决，
    # Alt 组合永远到不了。
    async with _editing_app(text="roll back") as app:
        _feed(app, Keys.Escape, "b")
        assert _editing_row(app).endswith(f"roll {GLYPHS['caret']}back")


@pytest.mark.asyncio
async def test_lone_escape_still_discards_after_the_flush_timeout():
    # `escape` 现在是 `escape b` 一族的前缀，处理器要等 `timeoutlen` 才认它是
    # 孤立的一个键。等到之后放弃编辑照旧——这正是 app 上那两个超时的用处。
    async with _editing_app(text="note") as app:
        _feed(app, Keys.Escape)
        assert GLYPHS["caret"] in "\n".join(_wizard_lines(app))
        await _settle(lambda: GLYPHS["caret"] not in "\n".join(_wizard_lines(app)))


@pytest.mark.asyncio
async def test_bracketed_paste_lands_flattened_and_says_so():
    # 旧实现的静默丢弃：对整段 `isprintable()` 求值，一个换行废掉整次粘贴。
    async with _editing_app() as app:
        _feed_paste(app, "line one\r\nline two")
        assert f"line one line two{GLYPHS['caret']}" in _editing_row(app)
        assert messages.text("controls.wizard.paste.flattened") in "\n".join(_wizard_lines(app))


@pytest.mark.asyncio
async def test_bracketed_paste_without_line_breaks_stays_quiet():
    async with _editing_app() as app:
        _feed_paste(app, "one line")
        assert f"one line{GLYPHS['caret']}" in _editing_row(app)
        assert messages.text("controls.wizard.paste.flattened") not in "\n".join(_wizard_lines(app))


@pytest.mark.asyncio
async def test_the_next_key_clears_the_paste_notice():
    async with _editing_app() as app:
        _feed_paste(app, "a\nb")
        _feed(app, "c")
        assert messages.text("controls.wizard.paste.flattened") not in "\n".join(_wizard_lines(app))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("content", "expected_text", "notice_key"),
    [
        (ClipboardContent(kind="text", text="from clipboard"), "from clipboard", ""),
        (ClipboardContent(kind="empty"), "", "controls.input.clipboard_empty"),
        (ClipboardContent(kind="image", data=b"png"), "", "controls.wizard.paste.not_text"),
    ],
)
async def test_ctrl_v_reads_the_system_clipboard(monkeypatch, content, expected_text, notice_key):
    # 图片/文件不是这里能吃的东西——自定义答案是一段自由文本，不是带附件的
    # 草稿；但它同样要说出来，而不是按一次 Ctrl+V 什么都不发生。
    from austere.tui.controls import wizard as wizard_module

    monkeypatch.setattr(wizard_module, "read_clipboard", lambda: content)
    async with _editing_app() as app:
        _feed(app, Keys.ControlV)
        if notice_key:
            await _settle(lambda: messages.text(notice_key) in "\n".join(_wizard_lines(app)))
        else:
            await _settle(lambda: expected_text in _editing_row(app))


@pytest.mark.asyncio
async def test_a_paste_that_drops_characters_does_not_claim_it_collapsed_them():
    # 两种改写分开报：折成空格内容还在，丢弃控制字符内容没了，用同一句话说
    # 会把「删掉了」讲成「折叠了」。
    async with _editing_app() as app:
        _feed_paste(app, "a\x00b")
        rendered = "\n".join(_wizard_lines(app))
        assert messages.text("controls.wizard.paste.stripped") in rendered
        assert messages.text("controls.wizard.paste.flattened") not in rendered


# ── 在途剪贴板的会话守卫 ──────────────────────────────────────────────────────
#
# `read_clipboard` 是 shell 出去读的，子进程超时 5 秒、WSL 还要先起 powershell，
# 等待窗口是秒级的。用户在没有任何反馈时按 Enter 提交完全现实，所以 await 回来
# 之后必须对表：内容属于哪一次编辑会话。


class _GatedClipboard:
    """卡住的剪贴板：`release()` 之前 `read_clipboard()` 不返回。"""

    def __init__(self, content):
        self._content = content
        self._gate = threading.Event()

    def __call__(self):
        assert self._gate.wait(timeout=5), "clipboard gate was never released"
        return self._content

    def release(self) -> None:
        self._gate.set()


@pytest.mark.asyncio
async def test_a_late_clipboard_read_does_not_land_in_another_question(monkeypatch):
    from austere.tui.controls import wizard as wizard_module

    clipboard = _GatedClipboard(ClipboardContent(kind="text", text="SECRET-FROM-Q1"))
    monkeypatch.setattr(wizard_module, "read_clipboard", clipboard)
    two = [
        {"title": "Q1", "why": "", "multiple": False, "options": [("a", "A"), ("b", "B")]},
        {"title": "Q2", "why": "", "multiple": False, "options": [("c", "C"), ("d", "D")]},
    ]
    async with _editing_app(two) as app:
        _feed(app, Keys.ControlV)  # 剪贴板卡住，屏幕上什么都没发生
        _feed(app, Keys.Enter)  # 用户不等了，提交空答案离开编辑器
        _feed(app, "3", "hello")  # 到下一题，重新开编辑器并输入
        clipboard.release()
        await _settle(lambda: not app._background_tasks)
        rendered = "\n".join(_wizard_lines(app))
        assert "SECRET-FROM-Q1" not in rendered
        assert _editing_row(app).endswith(f"hello{GLYPHS['caret']}")


@pytest.mark.asyncio
async def test_a_late_clipboard_notice_does_not_stick_to_a_later_screen(monkeypatch):
    # 提示是对**刚才那一次**按键的回应。编辑会话结束后它就无处可挂——挂在下一
    # 题的图例位置只会更误导，所以连同内容一起丢弃。
    from austere.tui.controls import wizard as wizard_module

    clipboard = _GatedClipboard(ClipboardContent(kind="empty"))
    monkeypatch.setattr(wizard_module, "read_clipboard", clipboard)
    async with _editing_app() as app:
        _feed(app, Keys.ControlV)
        _feed(app, Keys.Enter)
        clipboard.release()
        await _settle(lambda: not app._background_tasks)
        assert messages.text("controls.input.clipboard_empty") not in "\n".join(_wizard_lines(app))


@pytest.mark.asyncio
async def test_discarding_and_reopening_on_the_same_question_also_invalidates_the_read(monkeypatch):
    # 换题不是唯一的漏法：在同一道题上放弃再重开也是新一次会话，迟到的内容同样
    # 不该接到用户刚打的字后面。
    from austere.tui.controls import wizard as wizard_module

    clipboard = _GatedClipboard(ClipboardContent(kind="text", text="LATE"))
    monkeypatch.setattr(wizard_module, "read_clipboard", clipboard)
    async with _editing_app() as app:
        _feed(app, Keys.ControlV)
        _feed(app, Keys.ControlC)  # 放弃这次编辑
        _feed(app, "3", "fresh")  # 同一道题上重新打开
        clipboard.release()
        await _settle(lambda: not app._background_tasks)
        assert _editing_row(app).endswith(f"fresh{GLYPHS['caret']}")


# ── 非 tty 的逐题降级路径 ────────────────────────────────────────────────────


def _spec(question: str, options: list[tuple[str, str]], *, multiple: bool = False) -> dict:
    return {
        "question": {"question": question, "why": ""},
        "multiple": multiple,
        "options": [{"id": oid, "label": label} for oid, label in options],
    }


def _scripted_prompt(answers: list[str]):
    queued = list(answers)
    seen: list[str] = []

    async def read_prompt(prompt: str) -> str:
        seen.append(prompt)
        return queued.pop(0)

    return read_prompt, seen


@pytest.mark.asyncio
async def test_fallback_accepts_full_width_commas_between_indices():
    # 中文输入法下 `1，2` 与 `1,2` 是同一次输入；只认半角会让整行判为无效并
    # 静默重问一遍，用户看不出自己错在哪。
    spec = [_spec("Checks?", [("u", "Unit"), ("i", "Integ")], multiple=True)]
    read_prompt, _ = _scripted_prompt(["1，2"])

    assert await run_question_wizard_fallback(spec, read_prompt) == [(["u", "i"], "")]


@pytest.mark.asyncio
async def test_fallback_accepts_half_width_commas_and_spaces_alike():
    spec = [_spec("Checks?", [("u", "Unit"), ("i", "Integ")], multiple=True)]
    for raw in ("1,2", "1 2"):
        read_prompt, _ = _scripted_prompt([raw])
        assert await run_question_wizard_fallback(spec, read_prompt) == [(["u", "i"], "")]


@pytest.mark.asyncio
async def test_fallback_reprompts_on_an_unparsable_answer():
    spec = [_spec("Pick", [("a", "A")])]
    read_prompt, seen = _scripted_prompt(["nope", "1"])

    assert await run_question_wizard_fallback(spec, read_prompt) == [(["a"], "")]
    assert len(seen) == 2


@pytest.mark.asyncio
async def test_fallback_asks_for_custom_text_on_the_extra_index():
    spec = [_spec("Pick", [("a", "A")])]
    read_prompt, _ = _scripted_prompt(["2", "my own view"])

    assert await run_question_wizard_fallback(spec, read_prompt) == [([], "my own view")]


@pytest.mark.asyncio
async def test_fallback_returns_none_when_the_user_interrupts():
    spec = [_spec("Pick", [("a", "A")])]

    async def read_prompt(_prompt: str) -> str:
        raise KeyboardInterrupt

    assert await run_question_wizard_fallback(spec, read_prompt) is None


# ── framed in the persistent app (D47) ─────────────────────────────────────


def _render_framed_wizard(view, *, columns: int, rows: int = 24) -> list[str]:
    from prompt_toolkit.application import Application
    from prompt_toolkit.layout import Layout

    from austere.tui.controls.wizard import build_question_wizard_panel

    panel = build_question_wizard_panel(view, framed=True)
    app = Application(
        layout=Layout(panel.container, focused_element=panel.focus),
        input=DummyInput(),
        output=_SizedDummyOutput(columns, rows),
    )
    lines = _render_wizard_app(app, columns=columns, rows=rows)
    while lines and not lines[-1]:
        lines.pop()
    return lines


_FRAMED_VIEW = [
    {
        "title": "核心模块采用哪种数据流方案？",
        "why": "",
        "multiple": True,
        "options": [
            ("event", "事件溯源 · 每次变更追加事件，回放得到当前状态，长标签折行后挂在文本列下"),
            ("crud", "直接读写"),
        ],
    },
    {"title": "Risk?", "why": "", "multiple": False, "options": [("low", "Low")]},
]


def test_framed_wizard_takes_its_boundary_and_legend_from_the_frame():
    lines = _render_framed_wizard(_FRAMED_VIEW, columns=60)
    assert lines[0].startswith(f"{GLYPHS['frame_top_left']}{GLYPHS['section_rule']} questions ")
    # The frame's top border is the boundary: no full-width rule inside it.
    assert not any(GLYPHS["section_rule"] * 20 in line for line in lines[1:-1])
    assert lines[-1].startswith(GLYPHS["frame_bottom_left"])
    assert "esc cancel" in lines[-1] and "↑↓ options" in lines[-1]
    # The legend is not repeated inside the body.
    assert not any("esc cancel" in line for line in lines[1:-1])


def test_framed_wizard_prefolds_at_the_width_between_the_borders():
    columns = 60
    lines = _render_framed_wizard(_FRAMED_VIEW, columns=columns)
    side = GLYPHS["frame_side"]
    body = [line for line in lines[1:-1] if line.startswith(side)]
    # Every body row closes with the right border at the last column: the
    # prefolded option text never runs into it.
    assert all(line.endswith(side) and len(line) <= columns for line in body if line.strip(f" {side}"))
    first = next(index for index, line in enumerate(body) if "事件溯源" in line)
    # D32: the continuation hangs under the option text, not under the marker.
    assert body[first + 1].index(body[first + 1].strip(f" {side}")[0]) == body[first].index("事件溯源")


def test_framed_wizard_legend_sheds_conveniences_before_actions():
    lines = _render_framed_wizard(_FRAMED_VIEW, columns=48)
    legend = lines[-1]
    assert "options" in legend and "esc cancel" in legend
    assert "read options" not in legend
