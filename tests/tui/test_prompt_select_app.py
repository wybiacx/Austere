from __future__ import annotations

from types import SimpleNamespace

from prompt_toolkit.input import DummyInput
from prompt_toolkit.keys import Keys
from prompt_toolkit.output import DummyOutput

from austere.tui.controls import build_select_app
from austere.tui.controls.select import ChoiceLabel


def test_action_menu_numbers_actions_and_keeps_descriptions_quiet():
    app = build_select_app(
        "",
        [
            ("approve", ChoiceLabel("approve", "execute · the tool")),
            ("cancel", ChoiceLabel("cancel", "return to user")),
        ],
        input=DummyInput(),
        output=DummyOutput(),
    )
    fragments = app.layout.container.content.text()
    text = "".join(text for _style, text in fragments)
    assert "› 1. approve · execute · the tool" in text
    assert "  2. cancel  · return to user" in text
    assert ("class:menu.selected", "1. approve") in fragments
    assert ("class:menu.description", " · execute · the tool") in fragments
    assert ("class:menu.description", "  · return to user") in fragments
    captured = {}
    event = _menu_event(captured)
    _select_binding(app, "down")(event)
    fragments = app.layout.container.content.text()
    assert ("class:menu.selected", "2. cancel") in fragments
    assert ("class:menu.description", "  · return to user") in fragments
    _select_binding(app, "1")(event)
    assert captured["result"] == "approve"


def test_action_menu_aligns_labels_by_cell_width_and_numbers_current_page():
    from prompt_toolkit.utils import get_cwidth

    app = build_select_app(
        "",
        [
            ("a", ChoiceLabel("批准", "执行工具")),
            ("b", ChoiceLabel("cancel", "back")),
            ("c", ChoiceLabel("third", "hint")),
        ],
        page_size=2,
        input=DummyInput(),
        output=DummyOutput(),
    )
    lines = "".join(text for _style, text in app.layout.container.content.text()).splitlines()
    assert get_cwidth(lines[0].partition("·")[0]) == get_cwidth(lines[1].partition("·")[0])
    captured = {}
    event = _menu_event(captured)
    _select_binding(app, "right")(event)
    assert "1. third" in "".join(text for _style, text in app.layout.container.content.text())
    _select_binding(app, "1")(event)
    assert captured["result"] == "c"


def test_select_prompt_can_start_with_leading_blank():
    app = build_select_app(
        "answer drink",
        [("coffee", "1 Coffee"), ("tea", "2 Tea")],
        leading_blank=True,
        input=DummyInput(),
        output=DummyOutput(),
    )

    fragments = app.layout.container.content.text()
    text = "".join(fragment for _style, fragment in fragments)
    assert text.startswith("\n  answer drink\n")


def test_select_prompt_app_window_uses_menu_style():
    app = build_select_app(
        "select an action",
        [
            ("approve", "approve · execute the tool"),
            ("deny", "deny · cancel this call"),
        ],
        input=DummyInput(),
        output=DummyOutput(),
    )

    assert app.layout.container.style == "class:menu"


def test_select_prompt_binds_escape_to_cancel():
    app = build_select_app(
        "select an action",
        [
            ("approve", "approve · execute the tool"),
            ("deny", "deny · cancel this call"),
        ],
        input=DummyInput(),
        output=DummyOutput(),
    )

    keys = [binding.keys for binding in app.key_bindings.bindings]
    assert ("escape",) in keys


def test_select_prompt_can_customize_cancel_hint():
    app = build_select_app(
        "review plan",
        [("defer", "defer · pause review")],
        cancel_hint="defer",
        input=DummyInput(),
        output=DummyOutput(),
    )

    fragments = app.layout.container.content.text()
    text = "".join(fragment for _style, fragment in fragments)

    assert "esc defer" in text
    assert "esc cancel" not in text


def test_select_prompt_does_not_bind_or_advertise_shift_tab():
    app = build_select_app(
        "review plan",
        [
            ("approve", "approve · execute the approved plan"),
            ("reject", "reject with feedback · revise the plan"),
        ],
        input=DummyInput(),
        output=DummyOutput(),
    )

    keys = [binding.keys for binding in app.key_bindings.bindings]
    assert ("s-tab",) not in keys
    assert "shift+tab" not in "".join(text for _style, text in app.layout.container.content.text())


def test_select_prompt_binds_digit_shortcuts_for_each_choice():
    app = build_select_app(
        "answer drink",
        [("coffee", "1 Coffee"), ("tea", "2 Tea")],
        input=DummyInput(),
        output=DummyOutput(),
    )

    keys = [binding.keys for binding in app.key_bindings.bindings]
    assert ("1",) in keys
    assert ("2",) in keys
    assert ("3",) not in keys

    fragments = app.layout.container.content.text()
    text = "".join(fragment for _style, fragment in fragments)
    assert "1-2 / enter confirm" in text


def test_select_prompt_digit_confirms_choice_directly():
    app = build_select_app(
        "answer drink",
        [("coffee", "1 Coffee"), ("tea", "2 Tea")],
        input=DummyInput(),
        output=DummyOutput(),
    )
    binding = next(b for b in app.key_bindings.bindings if b.keys == ("2",))
    captured: dict[str, object] = {}

    binding.handler(SimpleNamespace(app=SimpleNamespace(exit=lambda *, result: captured.update(result=result))))

    assert captured["result"] == "tea"


def test_select_prompt_can_hide_hint_text():
    app = build_select_app(
        "answer color",
        [("red", "1 Red"), ("custom", "2 输入你的看法")],
        show_hint=False,
        input=DummyInput(),
        output=DummyOutput(),
    )

    fragments = app.layout.container.content.text()
    text = "".join(fragment for _style, fragment in fragments)
    assert "enter confirm" not in text


def test_select_prompt_pages_choices_with_left_right_keys():
    app = build_select_app(
        "select run",
        [(f"run-{index}", f"Run {index}") for index in range(7)],
        page_size=5,
        input=DummyInput(),
        output=DummyOutput(),
    )
    captured: dict[str, object] = {}
    event = SimpleNamespace(
        app=SimpleNamespace(invalidate=lambda: None, exit=lambda *, result: captured.update(result=result))
    )

    text = "".join(fragment for _style, fragment in app.layout.container.content.text())
    assert "Run 0" in text
    assert "Run 4" in text
    assert "Run 5" not in text
    assert "←→ page 1/2" in text

    _select_binding(app, "right")(event)
    text = "".join(fragment for _style, fragment in app.layout.container.content.text())
    assert "Run 0" not in text
    assert "Run 5" in text
    assert "Run 6" in text
    assert "←→ page 2/2" in text

    _select_binding(app, "enter")(event)
    assert captured["result"] == "run-5"


def test_select_prompt_digit_shortcuts_apply_to_current_page():
    app = build_select_app(
        "select run",
        [(f"run-{index}", f"Run {index}") for index in range(7)],
        page_size=5,
        input=DummyInput(),
        output=DummyOutput(),
    )
    captured: dict[str, object] = {}
    event = SimpleNamespace(
        app=SimpleNamespace(invalidate=lambda: None, exit=lambda *, result: captured.update(result=result))
    )

    _select_binding(app, "right")(event)
    _select_binding(app, "2")(event)

    assert captured["result"] == "run-6"


def test_select_prompt_without_paging_keeps_original_hint():
    app = build_select_app(
        "answer drink",
        [("coffee", "1 Coffee"), ("tea", "2 Tea")],
        input=DummyInput(),
        output=DummyOutput(),
    )

    text = "".join(fragment for _style, fragment in app.layout.container.content.text())
    assert "1-2 / enter confirm" in text
    assert "←→ page" not in text


def _select_binding(app, *keys):
    normalized = tuple(Keys.ControlM if key == "enter" else key for key in keys)
    return next(binding.handler for binding in app.key_bindings.bindings if binding.keys == normalized)


def test_select_prompt_renders_header_above_title():
    from prompt_toolkit.formatted_text import ANSI

    app = build_select_app(
        "select an action",
        [("approve", "1 approve")],
        header=ANSI("  panel line 1\n  panel line 2"),
        input=DummyInput(),
        output=DummyOutput(),
    )

    fragments = app.layout.container.content.text()
    text = "".join(fragment for _style, fragment in fragments)
    assert text.startswith("\n  panel line 1\n  panel line 2\n\n  select an action\n")


# ── 共享导航约定（D7） ───────────────────────────────────────────────────────


def _menu_event(captured: dict[str, object]):
    return SimpleNamespace(
        app=SimpleNamespace(invalidate=lambda: None, exit=lambda *, result: captured.update(result=result))
    )


def test_select_prompt_vim_keys_share_the_arrow_handlers():
    # 「同一套约定」的最强形式是同一个 handler：两条绑定指向同一个函数对象，
    # 就没有第二份行为可以漂移（不变量 3 在导航上的形态）。
    app = build_select_app(
        "select an action",
        [("a", "A"), ("b", "B")],
        page_size=1,
        input=DummyInput(),
        output=DummyOutput(),
    )

    for vim, arrow in (("k", "up"), ("j", "down"), ("h", "left"), ("l", "right")):
        assert _select_binding(app, vim) is _select_binding(app, arrow)


def test_select_prompt_clamps_the_cursor_at_the_first_choice():
    # D7：越界钳位而不是环绕。这个菜单的首尾常常是「批准」与「取消」——环绕
    # 过去正好是最危险的相邻。
    app = build_select_app(
        "select an action",
        [("approve", "approve"), ("deny", "deny"), ("cancel", "cancel")],
        input=DummyInput(),
        output=DummyOutput(),
    )
    captured: dict[str, object] = {}
    event = _menu_event(captured)

    _select_binding(app, "up")(event)
    _select_binding(app, "enter")(event)

    assert captured["result"] == "approve"


def test_select_prompt_clamps_the_cursor_at_the_last_choice():
    app = build_select_app(
        "select an action",
        [("approve", "approve"), ("deny", "deny"), ("cancel", "cancel")],
        default_index=2,
        input=DummyInput(),
        output=DummyOutput(),
    )
    captured: dict[str, object] = {}
    event = _menu_event(captured)

    _select_binding(app, "down")(event)
    _select_binding(app, "enter")(event)

    assert captured["result"] == "cancel"


def test_select_prompt_clamps_within_the_current_page():
    # 分页时钳位的边界是**页内**的首尾，不是整份清单的：↑↓ 走行，←→ 才翻页。
    app = build_select_app(
        "select run",
        [(f"run-{index}", f"Run {index}") for index in range(7)],
        page_size=5,
        input=DummyInput(),
        output=DummyOutput(),
    )
    captured: dict[str, object] = {}
    event = _menu_event(captured)

    _select_binding(app, "right")(event)  # page 2 holds run-5 / run-6
    _select_binding(app, "down")(event)
    _select_binding(app, "down")(event)  # clamped at the page's last row
    _select_binding(app, "enter")(event)

    assert captured["result"] == "run-6"
