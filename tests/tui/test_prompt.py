from __future__ import annotations

from prompt_toolkit.input import DummyInput
from prompt_toolkit.output import DummyOutput

from austere.core.tools.policy import PolicySet
from austere.tui.frontend import TerminalFrontend
from austere.tui.prompt import PROMPT_STYLE, _build_select_app
from austere.tui.theme import PALETTE


def _style_rules() -> dict[str, str]:
    return dict(PROMPT_STYLE.style_rules)


def test_select_prompt_menu_styles_use_default_background():
    rules = _style_rules()

    for name in ("menu", "menu.title", "menu.selected", "menu.item", "menu.marker", "menu.hint", "selected"):
        style = rules[name]
        assert "bg:default" in style
        assert "noreverse" in style


def test_select_prompt_menu_uses_prompt_accent():
    rules = _style_rules()

    for name in ("menu.title", "menu.selected", "menu.marker", "menu.hint", "selected"):
        assert PALETTE["accent"] in rules[name]


def test_bottom_toolbar_uses_prompt_accent():
    rules = _style_rules()

    for name in ("toolbar.key", "toolbar.sep"):
        assert PALETTE["accent"] in rules[name]
    assert PALETTE["accent"] not in rules["toolbar.value"]
    assert "ansiwhite" in rules["toolbar.value"]
    assert "ansiwhite" in rules["toolbar.hint"]


def test_read_prompt_binds_input_shortcuts():
    frontend = TerminalFrontend(PolicySet())

    keys = [binding.keys for binding in frontend._read_prompt_keys().bindings]

    assert ("c-l",) in keys


def test_select_prompt_app_window_uses_menu_style():
    app = _build_select_app(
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
    app = _build_select_app(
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


def test_select_prompt_without_auto_toggle_does_not_bind_shift_tab():
    app = _build_select_app(
        "review plan",
        [
            ("approve", "approve · execute the approved plan"),
            ("reject", "reject with feedback · revise the plan"),
        ],
        on_cycle_approval_mode=None,
        input=DummyInput(),
        output=DummyOutput(),
    )

    keys = [binding.keys for binding in app.key_bindings.bindings]
    assert ("s-tab",) not in keys
