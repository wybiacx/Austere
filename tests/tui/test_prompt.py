from __future__ import annotations

import asyncio
from os import terminal_size
from types import SimpleNamespace

import pytest
from prompt_toolkit.input import DummyInput
from prompt_toolkit.input.defaults import create_pipe_input
from prompt_toolkit.keys import Keys
from prompt_toolkit.output import DummyOutput

from austere.app.session import SessionStatus
from austere.core.tools.flow.policy import ApprovalMode, PolicySet, approval_mode_label
from austere.tui import adapter as v2_adapter
from austere.tui.adapter import TerminalAdapter, _context_status_fragments
from austere.tui.prompt import (
    PROMPT_STYLE,
    _build_question_wizard_app,
    _build_select_app,
    create_input_history,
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
        ApprovalMode.FS_AUTO: "class:toolbar.mode.fs_auto",
        ApprovalMode.FS_AUTO_SAFETY: "class:toolbar.mode.fs_auto_safety",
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

    # Every mode is a distinct color; the two fs-auto variants differ; and no
    # mode uses accent orange or warning yellow on this row.
    rules = _style_rules()
    resolved = [rules[style.removeprefix("class:")] for style in modes.values()]
    assert len(set(resolved)) == len(resolved)
    assert rules["toolbar.mode.fs_auto"] != rules["toolbar.mode.fs_auto_safety"]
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


def test_read_prompt_binds_input_shortcuts():
    frontend = TerminalAdapter(PolicySet())

    keys = [binding.keys for binding in frontend._read_prompt_keys().bindings]

    assert ("c-l",) in keys
    assert ("escape", "escape") not in keys


def test_read_prompt_binds_rollback_shortcut_when_enabled():
    frontend = TerminalAdapter(PolicySet())

    keys = [binding.keys for binding in frontend._read_prompt_keys(allow_rollback_shortcut=True).bindings]

    assert ("c-l",) in keys
    assert ("escape", "escape") in keys


def test_read_prompt_double_escape_returns_rollback_command():
    frontend = TerminalAdapter(PolicySet())
    binding = next(
        binding
        for binding in frontend._read_prompt_keys(allow_rollback_shortcut=True).bindings
        if binding.keys == ("escape", "escape")
    )
    result = {}

    def exit_app(*, result: str) -> None:
        result_holder["result"] = result

    result_holder = result
    event = SimpleNamespace(app=SimpleNamespace(exit=exit_app))

    binding.handler(event)

    assert result["result"] == "/rollback"


@pytest.mark.asyncio
async def test_read_prompt_one_shot_echoes_without_rules(recording_console, monkeypatch):
    captured_keys = []

    class TtyStdin:
        def isatty(self) -> bool:
            return True

    class FakeSession:
        def __init__(self, **kwargs) -> None:
            pass

        async def prompt_async(self, prompt_text, **kwargs):
            captured_keys.append([binding.keys for binding in kwargs["key_bindings"].bindings])
            return "hello"

    frontend = TerminalAdapter(PolicySet())
    # With no persistent controller, read_prompt falls to the modal one-shot path,
    # which constructs a PromptSession; stub it so no real TTY is touched.
    monkeypatch.setattr(v2_adapter.sys, "stdin", TtyStdin())
    monkeypatch.setattr(v2_adapter, "PromptSession", FakeSession)

    assert await frontend.read_prompt() == "hello"
    assert ("escape", "escape") not in captured_keys[-1]
    assert await frontend.read_prompt(allow_rollback_shortcut=True) == "hello"
    assert ("escape", "escape") in captured_keys[-1]
    lines = [line for line in recording_console.export_text().splitlines() if line]
    assert lines
    assert not any(line.startswith("─") for line in lines)
    assert all("› hello" in line for line in lines)


@pytest.mark.asyncio
async def test_one_shot_prompt_echoes_as_user_message_without_rules(recording_console, monkeypatch):
    captured: dict[str, object] = {}

    class FakeSession:
        def __init__(self, **kwargs) -> None:
            captured["erase_when_done"] = kwargs["erase_when_done"]

        async def prompt_async(self, prompt_text, **kwargs):
            captured["prompt_text"] = prompt_text
            return "hello"

    frontend = TerminalAdapter(PolicySet())
    monkeypatch.setattr(v2_adapter, "PromptSession", FakeSession)

    result = await frontend._one_shot_prompt("your view ", allow_rollback_shortcut=False)

    assert result == "hello"
    assert captured["erase_when_done"] is True
    assert captured["prompt_text"] == [("class:prompt", "› "), ("class:muted", "your view  ")]
    lines = recording_console.export_text().splitlines()
    assert len(lines) == 2
    assert "› your view  hello" in lines[0]
    assert lines[1] == ""
    assert not lines[0].startswith("─")


def test_select_prompt_can_start_with_leading_blank():
    app = _build_select_app(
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


def test_select_prompt_can_customize_cancel_hint():
    app = _build_select_app(
        "review plan",
        [("defer", "defer · pause review")],
        cancel_hint="defer",
        input=DummyInput(),
        output=DummyOutput(),
    )

    fragments = app.layout.container.content.text()
    text = "".join(fragment for _style, fragment in fragments)

    assert "Esc defer" in text
    assert "Esc cancel" not in text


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


def test_select_prompt_binds_digit_shortcuts_for_each_choice():
    app = _build_select_app(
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
    assert "1-2 / Enter confirm" in text


def test_select_prompt_digit_confirms_choice_directly():
    app = _build_select_app(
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
    app = _build_select_app(
        "answer color",
        [("red", "1 Red"), ("custom", "2 输入你的看法")],
        show_hint=False,
        input=DummyInput(),
        output=DummyOutput(),
    )

    fragments = app.layout.container.content.text()
    text = "".join(fragment for _style, fragment in fragments)
    assert "Enter confirm" not in text


# ── ask_user_question live wizard ────────────────────────────────────────────

_WIZARD_VIEW = [
    {"title": "Risk?", "why": "", "multiple": False, "options": [("low", "Low"), ("fast", "Fast")]},
    {"title": "Verify?", "why": "ctx", "multiple": True, "options": [("unit", "Unit"), ("integ", "Integ")]},
]


async def _drive_wizard(view, keys: str):
    with create_pipe_input() as inp:
        inp.send_text(keys)
        app = _build_question_wizard_app(view, input=inp, output=DummyOutput())
        return await asyncio.wait_for(app.run_async(), timeout=5)


def _wizard_lines(app):
    return "".join(t for _s, t in app.layout.container.content.text()).split("\n")


def test_wizard_renders_rule_progress_title_and_neutral_styles():
    app = _build_question_wizard_app(_WIZARD_VIEW, input=DummyInput(), output=DummyOutput())
    fragments = app.layout.container.content.text()
    text = "".join(fragment for _style, fragment in fragments)
    styles = {style for style, _text in fragments}
    # Progress dots + count on the left, the Submit affordance on the right, the
    # free-text row, and question switching are all present.
    assert "●" in text and "○" in text
    assert "1/2" in text
    assert "Risk?" in text
    assert "输入你的看法" in text
    assert "提交" in text
    assert "←→ 切题" in text
    # Plain gray/white palette only — the rule plus wizard.* classes, nothing
    # from the accent (menu.*) menu.
    allowed = {"", "class:rule"} | {f"class:wizard.{name}" for name in ("active", "item", "title", "hint")}
    assert styles <= allowed


def test_wizard_top_rule_is_indented_two_cols_each_side():
    app = _build_question_wizard_app(_WIZARD_VIEW, input=DummyInput(), output=DummyOutput())
    rule = _wizard_lines(app)[0]
    # 2-space indent on the left; the dashes stop short of the right edge too
    # (default width 80 → 76 dashes → a 78-col line, leaving 2 on the right).
    assert rule.startswith("  ─") and rule.endswith("─")
    assert 2 < len(rule) <= 78


def test_wizard_submit_step_pins_submit_right_and_lists_questions():
    app = _build_question_wizard_app(_WIZARD_VIEW, input=DummyInput(), output=DummyOutput())
    kb = {binding.keys: binding for binding in app.key_bindings.bindings}
    ev = SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None))
    kb[("right",)].handler(ev)
    kb[("right",)].handler(ev)  # step past both questions onto the submit step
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
    # "3" opens the inline editor (the custom row); the text is typed and Enter
    # commits it (staying on the question). → to submit, Enter finishes.
    assert await _drive_wizard(single, "3note here\r\x1b[C\r") == [([], "note here")]


@pytest.mark.asyncio
async def test_wizard_single_select_and_custom_are_mutually_exclusive():
    single = [{"title": "Pick", "why": "", "multiple": False, "options": [("a", "A"), ("b", "B")]}]
    # Pick 'a' (auto-advances to submit), ← back, ↓↓ to the custom row, type
    # "note", commit, → submit, Enter — the custom answer replaces the pick.
    assert await _drive_wizard(single, "1\x1b[D\x1b[B\x1b[B\rnote\r\x1b[C\r") == [([], "note")]
    # Reverse order: custom first, then pick 'a' — the pick wins and clears the
    # custom text, so the question never returns both.
    assert await _drive_wizard(single, "\x1b[B\x1b[B\rnote\r1\r") == [(["a"], "")]


@pytest.mark.asyncio
async def test_wizard_multi_select_keeps_option_and_custom_together():
    multi = [{"title": "V", "why": "", "multiple": True, "options": [("u", "U"), ("i", "I")]}]
    # Multi-select custom is additive — the option AND the custom both return.
    assert await _drive_wizard(multi, "1\x1b[B\x1b[B\rx\r\x1b[B\r\r") == [(["u"], "x")]


def test_wizard_inline_editor_stays_on_the_custom_row():
    view = [{"title": "Q", "why": "", "multiple": False, "options": [("a", "A"), ("b", "B")]}]
    app = _build_question_wizard_app(view, input=DummyInput(), output=DummyOutput())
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


# ── persistent input history hardening ───────────────────────────────────────
# NOTE: `create_input_history` is imported at module load, so the autouse
# conftest fixture that monkeypatches the module attribute does not affect it.


def test_create_input_history_keeps_file_private_and_ignores_leading_space(tmp_path):
    import os

    target = tmp_path / "history"
    history = create_input_history(target)
    if os.name != "nt":
        assert (target.stat().st_mode & 0o777) == 0o600

    history.append_string("hello world")
    history.append_string(" secret token")  # ignorespace convention: not recorded
    text = target.read_text()
    assert "hello world" in text
    assert "secret token" not in text


def test_create_input_history_trims_retention_to_newest_entries(tmp_path):
    target = tmp_path / "history"
    seed = create_input_history(target)
    for index in range(30):
        seed.append_string(f"entry {index}")

    create_input_history(target, max_entries=10)

    text = target.read_text()
    assert "entry 29" in text
    assert "entry 20" in text
    assert "entry 19\n" not in text


def test_create_input_history_falls_back_to_memory_when_dir_unusable(tmp_path):
    from prompt_toolkit.history import InMemoryHistory

    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory")
    history = create_input_history(blocker / "sub" / "history")
    assert isinstance(history, InMemoryHistory)


def test_select_prompt_renders_header_above_title():
    from prompt_toolkit.formatted_text import ANSI

    app = _build_select_app(
        "select an action",
        [("approve", "1 approve")],
        header=ANSI("  panel line 1\n  panel line 2"),
        input=DummyInput(),
        output=DummyOutput(),
    )

    fragments = app.layout.container.content.text()
    text = "".join(fragment for _style, fragment in fragments)
    assert text.startswith("\n  panel line 1\n  panel line 2\n\n  select an action\n")
