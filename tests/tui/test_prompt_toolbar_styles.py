from __future__ import annotations

from os import terminal_size

from austere.app.session import SessionStatus
from austere.core.tools.flow.policy import ApprovalMode, PolicySet, approval_mode_label
from austere.tui.adapter import TerminalAdapter, _context_status_fragments
from austere.tui.prompt import (
    PROMPT_STYLE,
)
from austere.tui.theme import PALETTE


def _status(**kwargs) -> SessionStatus:
    values = {
        "mode": "react-v2",
        "model": "",
        "reasoning": "default",
        "mcp_enabled": False,
        "approval_mode": ApprovalMode.MANUAL,
        "context_tokens": 0,
        "context_limit_tokens": 0,
        "context_overflow_tokens": 0,
        "tasks": (),
    }
    values.update(kwargs)
    return SessionStatus(**values)


def _style_rules() -> dict[str, str]:
    return dict(PROMPT_STYLE.style_rules)


def test_select_prompt_menu_styles_use_default_background():
    rules = _style_rules()

    for name in ("menu", "menu.title", "menu.selected", "menu.item", "menu.marker", "menu.hint", "selected"):
        style = rules[name]
        assert "bg:default" in style
        assert "noreverse" in style


def test_select_prompt_menu_matches_wizard_gray_white_scheme():
    rules = _style_rules()

    # Select menus share the ask_user_question wizard's gray/white scheme — no
    # accent orange. Title / selected / cursor read white; items / hint gray.
    for name in ("menu.title", "menu.selected", "menu.marker"):
        assert "ansiwhite" in rules[name]
        assert PALETTE["accent"] not in rules[name]
    for name in ("menu.item", "menu.hint"):
        assert PALETTE["muted"] in rules[name]
        assert PALETTE["accent"] not in rules[name]


def test_bottom_toolbar_uses_no_accent():
    rules = _style_rules()

    # The persistent status row is white values on a dim gray skeleton — no
    # accent orange, and the separators/labels recede to `subtle` (rule color).
    for name in ("toolbar.key", "toolbar.sep"):
        assert PALETTE["accent"] not in rules[name]
        assert PALETTE["subtle"] in rules[name]
    assert PALETTE["accent"] not in rules["toolbar.value"]
    assert "ansiwhite" in rules["toolbar.value"]
    assert "ansiwhite" in rules["toolbar.hint"]


def test_bottom_toolbar_shows_model_and_reasoning_without_standing_labels():
    frontend = TerminalAdapter(PolicySet())
    frontend.apply_status(_status(model="deepseek-v4-pro", reasoning="high"))

    fragments = frontend._bottom_toolbar()
    text = "".join(fragment for _style, fragment in fragments)

    # Model / approval carry no "model "/"approval " label word anymore.
    assert "model " not in text
    assert "approval " not in text
    assert "mode react-v2" not in text
    assert "provider" not in text
    assert "deepseek-v4-pro · high" in text
    assert "manual" in text
    assert "thinking" not in text
    assert "trust" not in text
    assert "shift+tab approval" not in text
    assert "Shift+Tab" not in text
    assert "Ctrl+L" not in text


def test_input_arrow_white_history_arrow_dim():
    from austere.tui.theme import ATELIER_THEME

    # Live input arrow (prompt_toolkit) is white — not accent orange.
    rules = _style_rules()
    assert "ansiwhite" in rules["prompt"]
    assert PALETTE["accent"] not in rules["prompt"]
    # The echoed/replayed user-message arrow (Rich) recedes to dim gray.
    history_arrow = str(ATELIER_THEME.styles["prompt"])
    assert PALETTE["subtle"] in history_arrow
    assert PALETTE["accent"] not in history_arrow


def test_bottom_toolbar_leads_with_color_coded_mode_and_dims_model():
    modes = {
        ApprovalMode.MANUAL: "class:toolbar.mode.manual",
        ApprovalMode.AUTO_EDITS: "class:toolbar.mode.auto_edits",
        ApprovalMode.AUTO: "class:toolbar.mode.full_auto",
    }
    for mode, style in modes.items():
        frontend = TerminalAdapter(PolicySet(approval_mode=mode))
        frontend.apply_status(_status(model="deepseek-v4-pro", reasoning="max", approval_mode=mode))
        fragments = frontend._bottom_toolbar()

        # 2-col inset, then the mode leads in its own color.
        assert fragments[0] == ("", "  ")
        assert fragments[1] == (style, approval_mode_label(mode))
        # Model + reasoning trail in a dim gray, after the mode.
        text = "".join(fragment for _s, fragment in fragments)
        assert text.index(approval_mode_label(mode)) < text.index("deepseek-v4-pro")
        assert [s for s, t in fragments if t in ("deepseek-v4-pro", "max")] == [
            "class:toolbar.model",
            "class:toolbar.model",
        ]

    # Every mode is a distinct color; and no mode uses accent orange or
    # warning yellow on this row.
    rules = _style_rules()
    resolved = [rules[style.removeprefix("class:")] for style in modes.values()]
    assert len(set(resolved)) == len(resolved)
    for style in modes.values():
        rule = rules[style.removeprefix("class:")]
        assert PALETTE["accent"] not in rule
        assert PALETTE["warning"] not in rule


def test_bottom_toolbar_shows_context_usage_on_the_right(monkeypatch):
    monkeypatch.setattr("austere.tui.adapter.shutil.get_terminal_size", lambda fallback: terminal_size((100, 24)))
    frontend = TerminalAdapter(PolicySet())
    frontend.apply_status(
        _status(
            model="deepseek-v4-pro",
            reasoning="max",
            context_tokens=8177,
            context_limit_tokens=800000,
        )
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


def test_context_status_fragments_omit_bar_at_zero_percent():
    # 0% draws no bar (the row of empty ▱ read as an unfinished placeholder).
    assert _context_status_fragments(0, 800000) == [
        ("class:toolbar.key", "ctx "),
        ("class:toolbar.value", "0%"),
    ]


def test_context_status_fragments_include_danger_marker_on_overflow():
    assert _context_status_fragments(810000, 800000, 10000) == [
        ("class:toolbar.key", "ctx "),
        ("class:toolbar.ctx.danger", "▰▰▰▰▰▰▰▰"),
        ("class:toolbar.ctx.empty", ""),
        ("class:toolbar.value", " 101%"),
        ("class:toolbar.ctx.danger", "!"),
    ]
