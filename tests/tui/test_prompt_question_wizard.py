from __future__ import annotations

import asyncio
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

from austere.tui.controls import build_question_wizard_app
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
    # T7 守卫：进度点用 wizard 专用字形对，● 不再出现在 wizard 里（块头单义）。
    assert GLYPHS["wizard_step_current"] in text and GLYPHS["wizard_step"] in text
    assert "●" not in text
    assert "1/2" in text
    assert "Risk?" in text
    assert "输入你的看法" in text
    assert "提交" in text
    assert "←→ 切题" in text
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
    text = "\n".join(lines)

    assert "尾部标题" in text
    assert "尾部原因" in text
    assert "尾部选项" in text
    title_tail = next(line for line in lines if "尾部标题" in line)
    assert title_tail.startswith("  ") and not title_tail.startswith("    ")
    for suffix in ("尾部原因", "尾部选项"):
        wrapped_line = next(line for line in lines if suffix in line)
        assert wrapped_line.startswith("    ")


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
    assert any("›  4 ○" in line for line in lines)
    assert "第4项尾部" in "\n".join(lines)

    kb[("down",)].handler(ev)
    lines = _render_wizard_app(app, columns=36, rows=24)
    assert any("›  5 输入你的看法" in line for line in lines)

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
    assert any("›  6 下一题 next" in line for line in lines)


def test_wizard_top_rule_has_symmetric_visual_indent():
    rule = _render_wizard_lines(_WIZARD_VIEW, columns=80, trim_right=False)[0]
    assert rule == "  " + "─" * 76 + "  "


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
    assert any("还有第 1 题未作答" in line for line in lines)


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
    assert progress.rstrip().endswith("提交 submit")
    assert progress.index("提交") > 40
    assert "确认提交" in "\n".join(lines)
    assert "1. Risk?" in "\n".join(lines) and "2. Verify?" in "\n".join(lines)


@pytest.mark.asyncio
async def test_wizard_single_select_picks_and_auto_advances():
    single = [{"title": "Pick", "why": "", "multiple": False, "options": [("a", "A"), ("b", "B")]}]
    # A single-select pick advances to the next step (here the submit step);
    # Enter there finishes.
    assert await _drive_wizard(single, "1\r") == [(["a"], "")]


@pytest.mark.asyncio
async def test_wizard_single_arrows_then_enter_picks_and_advances():
    single = [{"title": "Pick", "why": "", "multiple": False, "options": [("a", "A"), ("b", "B")]}]
    # ↓ highlights the second option; Enter picks it AND advances to submit; a
    # second Enter finishes.
    assert await _drive_wizard(single, "\x1b[B\r\r") == [(["b"], "")]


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
    # The typed text edits in place on the "输入你的看法" row itself — there is
    # no separate editor line below it.
    row = next(line for line in _wizard_lines(app) if "输入你的看法" in line)
    assert "note▌" in row


@pytest.mark.asyncio
async def test_wizard_cancel_returns_none():
    single = [{"title": "Pick", "why": "", "multiple": False, "options": [("a", "A"), ("b", "B")]}]
    assert await _drive_wizard(single, "\x03") is None


# ── 共享导航约定（doc/tui_unification.md 阶段 10，I1/D7） ─────────────────────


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
    assert any("›  3 输入你的看法" in line for line in _wizard_lines(app))


def test_wizard_clamps_question_steps_instead_of_wrapping():
    # 题目与提交步是一条有序流水线：从第一题左键环绕到「提交」，会把「回去改
    # 上一题」变成「跳到交卷」。
    app = _wizard_app()
    _kb, handlers, ev = _wizard_keys(app)

    handlers["_prev"](ev)
    assert "1/2" in "\n".join(_wizard_lines(app))

    for _ in range(4):  # two questions then the submit step, and no further
        handlers["_next"](ev)
    assert "确认提交" in "\n".join(_wizard_lines(app))
    handlers["_next"](ev)
    assert "确认提交" in "\n".join(_wizard_lines(app))


def test_space_toggles_a_multi_select_option():
    app = _wizard_app()
    _kb, handlers, ev = _wizard_keys(app)

    handlers["_next"](ev)  # question 2 is the multi-select one
    handlers["_toggle"](ev)

    assert any("☑ Unit" in line for line in _wizard_lines(app))


def test_space_does_nothing_on_a_single_select_question():
    # I1 的共享 Space 约定：只在多选表切换勾选。空格是滚屏的肌肉记忆键，在单选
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

    assert "输入你的看法：" not in "\n".join(_wizard_lines(app))
