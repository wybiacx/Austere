from __future__ import annotations

from os import terminal_size

from prompt_toolkit.input import DummyInput
from prompt_toolkit.output import DummyOutput

from austere.core.tools.policy import PolicySet
from austere.tui.frontend import TerminalFrontend, _context_status_fragments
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

    for name in ("toolbar.key", "toolbar.sep", "toolbar.trust"):
        assert PALETTE["accent"] in rules[name]
    assert PALETTE["accent"] not in rules["toolbar.value"]
    assert "ansiwhite" in rules["toolbar.value"]
    assert "ansiwhite" in rules["toolbar.hint"]


def test_bottom_toolbar_shows_model_reasoning_and_lowercase_trust():
    frontend = TerminalFrontend(PolicySet())
    frontend.set_status(model="deepseek-v4-pro", reasoning="high", trust=True)

    fragments = frontend._bottom_toolbar()
    text = "".join(fragment for _style, fragment in fragments)

    assert ("class:toolbar.key", "mode ") not in fragments
    assert "mode react-v2" not in text
    assert "provider" not in text
    assert "model deepseek-v4-pro" in text
    assert "deepseek-v4-pro high" in text
    assert "deepseek-v4-pro  ·  high" not in text
    assert "thinking" not in text
    assert "trust" in text
    assert "TRUST" not in text
    assert "shift+tab approval" not in text
    assert "ctrl+l clear input" not in text
    assert "Shift+Tab" not in text
    assert "Ctrl+L" not in text


def test_bottom_toolbar_shows_lowercase_non_trust():
    frontend = TerminalFrontend(PolicySet())

    fragments = frontend._bottom_toolbar()
    text = "".join(fragment for _style, fragment in fragments)

    assert "non-trust" in text


def test_bottom_toolbar_shows_context_usage_on_the_right(monkeypatch):
    monkeypatch.setattr("austere.tui.frontend.shutil.get_terminal_size", lambda fallback: terminal_size((100, 24)))
    frontend = TerminalFrontend(PolicySet())
    frontend.set_status(
        model="deepseek-v4-pro",
        reasoning="max",
        context_tokens=8177,
        context_limit_tokens=800000,
    )

    fragments = frontend._bottom_toolbar()
    text = "".join(fragment for _style, fragment in fragments)

    assert "ctx ▰▱▱▱▱▱▱▱ 1%" in text
    assert "8.2k" not in text
    assert fragments[-4:] == [
        ("class:toolbar.key", "ctx "),
        ("class:toolbar.ctx.low", "▰"),
        ("class:toolbar.ctx.empty", "▱▱▱▱▱▱▱"),
        ("class:toolbar.value", " 1%"),
    ]
    assert fragments[-5][1].startswith("  ")
    assert len(text) == 96


def test_context_status_fragments_include_danger_marker_on_overflow():
    assert _context_status_fragments(810000, 800000, 10000) == [
        ("class:toolbar.key", "ctx "),
        ("class:toolbar.ctx.danger", "▰▰▰▰▰▰▰▰"),
        ("class:toolbar.ctx.empty", ""),
        ("class:toolbar.value", " 101%"),
        ("class:toolbar.ctx.danger", "!"),
    ]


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
