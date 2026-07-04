from __future__ import annotations

from os import terminal_size
from types import SimpleNamespace

import pytest
from prompt_toolkit.input import DummyInput
from prompt_toolkit.output import DummyOutput

from austere.app.session import SessionStatus
from austere.core.tools.flow.policy import ApprovalMode, PolicySet
from austere.tui import adapter as v2_adapter
from austere.tui.adapter import TerminalAdapter, _context_status_fragments
from austere.tui.prompt import PROMPT_STYLE, _build_multi_select_app, _build_select_app, create_input_history
from austere.tui.theme import PALETTE


def _status(**kwargs) -> SessionStatus:
    values = {
        "mode": "react-v2",
        "model": "",
        "reasoning": "default",
        "mcp_enabled": False,
        "trust_enabled": False,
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
    frontend = TerminalAdapter(PolicySet())
    frontend.apply_status(_status(model="deepseek-v4-pro", reasoning="high", trust_enabled=True))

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
    frontend = TerminalAdapter(PolicySet())

    fragments = frontend._bottom_toolbar()
    text = "".join(fragment for _style, fragment in fragments)

    assert "non-trust" in text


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
async def test_read_prompt_rules_print_without_transcript_margin(recording_console, monkeypatch):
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
    assert all(line.startswith("─") for line in lines)


@pytest.mark.asyncio
async def test_one_shot_prompt_can_echo_as_user_message_without_rules(recording_console, monkeypatch):
    captured: dict[str, object] = {}

    class FakeSession:
        def __init__(self, **kwargs) -> None:
            captured["erase_when_done"] = kwargs["erase_when_done"]

        async def prompt_async(self, prompt_text, **kwargs):
            captured["prompt_text"] = prompt_text
            return "hello"

    frontend = TerminalAdapter(PolicySet())
    monkeypatch.setattr(v2_adapter, "PromptSession", FakeSession)

    result = await frontend._one_shot_prompt(
        "your view ",
        allow_rollback_shortcut=False,
        echo_as_user_message=True,
    )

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


def test_multi_select_prompt_can_start_with_leading_blank():
    app = _build_multi_select_app(
        "answer work",
        [("focus", "1 Focus"), ("done", "完成选择")],
        done_value="done",
        leading_blank=True,
        input=DummyInput(),
        output=DummyOutput(),
    )

    fragments = app.layout.container.content.text()
    text = "".join(fragment for _style, fragment in fragments)
    assert text.startswith("\n  answer work\n")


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


def test_multi_select_prompt_binds_space_and_escape():
    app = _build_multi_select_app(
        "answer verify",
        [
            ("unit", "Unit tests"),
            ("integration", "Integration tests"),
            ("__done__", "完成选择"),
        ],
        done_value="__done__",
        input=DummyInput(),
        output=DummyOutput(),
    )

    assert app.layout.container.style == "class:menu"
    keys = [binding.keys for binding in app.key_bindings.bindings]
    assert (" ",) in keys
    assert ("c-m",) in keys
    assert ("escape",) in keys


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


def test_multi_select_digit_toggles_and_done_digit_confirms():
    app = _build_multi_select_app(
        "answer verify",
        [("unit", "1 Unit"), ("integration", "2 Integration"), ("__done__", "3 完成选择")],
        done_value="__done__",
        input=DummyInput(),
        output=DummyOutput(),
    )
    bindings = {binding.keys: binding for binding in app.key_bindings.bindings}
    toggle_event = SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None))
    bindings[("1",)].handler(toggle_event)
    bindings[("2",)].handler(toggle_event)
    bindings[("2",)].handler(toggle_event)  # second press un-toggles

    captured: dict[str, object] = {}
    bindings[("3",)].handler(
        SimpleNamespace(app=SimpleNamespace(exit=lambda *, result: captured.update(result=result)))
    )

    assert captured["result"] == ["unit"]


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
