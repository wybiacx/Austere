from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from austere.app.views import ModelRow, ModelsView, ModelSwitchView, ReasoningOptionsView
from austere.tui import adapter as adapter_module
from austere.tui import messages, selection
from austere.tui.controls import V2CommandCompleter, build_select_app
from austere.tui.screens import print_help
from tests.helpers.tui_approval import _frontend, _TtyStdin


@pytest.mark.parametrize("code", ["effort_rejected", "parameters_rejected"])
@pytest.mark.parametrize("repair", [False, True])
def test_remote_rejection_shows_current_setting_and_truthful_recovery(recording_console, code, repair):
    selection.print_model_result(
        _frontend(),
        ModelSwitchView(
            code=code,
            operation="effort",
            model="test-model",
            reasoning="xhigh",
            effort_repair=repair,
        ),
    )
    text = recording_console.export_text()
    assert "test-model" in text and "xhigh" in text
    if code == "parameters_rejected":
        assert "does not establish" in text
    if repair:
        assert "/effort default" in text and "/resume" in text
    else:
        assert "not eligible" in text and "/resume" not in text


def _models():
    return ModelsView(
        models=(
            ModelRow("one", "a", "same-name"),
            ModelRow("two", "a", "same-name", current=True),
        ),
        reasoning="medium",
    )


@pytest.mark.asyncio
async def test_model_menu_uses_numbered_values_and_provider_identity(recording_console, monkeypatch):
    captured = {}

    async def select(self, title, choices, **kwargs):
        captured.update(title=title, choices=choices, **kwargs)
        return "1"

    monkeypatch.setattr(adapter_module.TerminalAdapter, "_select_prompt", select)
    result = await _frontend().select_model(_models())
    assert result.provider == "one"
    assert captured["default_index"] == 1
    assert "allow_approval_mode_cycle" not in captured
    assert captured["page_size"] == 7
    assert [value for value, _ in captured["choices"]] == ["1", "2"]
    assert "one / a" in captured["choices"][0][1]
    assert "(current)" in captured["choices"][1][1]


@pytest.mark.asyncio
async def test_reasoning_menu_marks_current_option_and_default_means_config(recording_console, monkeypatch):
    captured = {}

    async def select(self, title, choices, **kwargs):
        captured.update(choices=choices, **kwargs)
        return "2"

    monkeypatch.setattr(adapter_module.TerminalAdapter, "_select_prompt", select)
    view = ReasoningOptionsView(
        model=_models().models[0], options=("default", "low", "high"), selected="high", default_reasoning="medium"
    )
    assert await _frontend().select_reasoning(view) == "low"
    assert captured["default_index"] == 2
    assert captured["choices"][0][1] == "configured default (medium)"
    assert "allow_approval_mode_cycle" not in captured


@pytest.mark.asyncio
async def test_protocol_menu_explains_unverified_native_input(recording_console, monkeypatch):
    async def select(self, title, choices, **kwargs):
        return "2"

    monkeypatch.setattr(adapter_module.TerminalAdapter, "_select_prompt", select)
    view = ReasoningOptionsView(
        model=_models().models[0],
        options=("default", "xhigh"),
        source="protocol",
        accepts_native=True,
    )
    assert await _frontend().select_reasoning(view) == "xhigh"
    text = recording_console.export_text()
    assert "not verified" in text and "/effort <value>" in text


@pytest.mark.asyncio
async def test_non_tty_can_choose_model_with_shared_alias_and_multi_digit_index(recording_console, monkeypatch):
    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: False))
    ui = _frontend()
    prompts = []

    async def read(label="", **kwargs):
        prompts.append(label)
        return "12"

    monkeypatch.setattr(ui, "read_prompt", read)
    view = ModelsView(models=tuple(ModelRow(str(i), "shared", "model") for i in range(12)))
    result = await ui.select_model(view)
    assert result.provider == "11"
    assert "[12]11 / shared" in prompts[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("keys,expected", [("\x1b[A\r", "one"), ("\x1b", None)])
async def test_actual_model_menu_keyboard_selection_and_escape(recording_console, monkeypatch, keys, expected):
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    with create_pipe_input() as pipe:

        def build(title, choices, default_index=0, **kwargs):
            return build_select_app(title, choices, default_index, input=pipe, output=DummyOutput(), **kwargs)

        monkeypatch.setattr(adapter_module, "build_select_app", build)
        pipe.send_text(keys)
        result = await asyncio.wait_for(_frontend().select_model(_models()), timeout=5)
    assert (result.provider if result else None) == expected


@pytest.mark.asyncio
async def test_actual_reasoning_menu_pages_and_confirmation_can_cancel(recording_console, monkeypatch):
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    with create_pipe_input() as pipe:

        def build(title, choices, default_index=0, **kwargs):
            return build_select_app(title, choices, default_index, input=pipe, output=DummyOutput(), **kwargs)

        monkeypatch.setattr(adapter_module, "build_select_app", build)
        options = tuple(f"level-{i}" for i in range(10))
        pipe.send_text("\x1b[C\r")
        view = ReasoningOptionsView(model=_models().models[0], options=options, selected=options[0])
        chosen = await asyncio.wait_for(_frontend().select_reasoning(view), timeout=5)
        assert chosen == "level-7"
    with create_pipe_input() as pipe:
        pipe.send_text("\x1b[B\r")
        assert not await asyncio.wait_for(
            _frontend().confirm_model(ModelSwitchView(model="x", reasoning="high")), timeout=5
        )


@pytest.mark.parametrize(
    "code",
    [
        "changed",
        "unchanged",
        "canceled",
        "unavailable",
        "busy",
        "paused",
        "images",
        "reasoning_unavailable",
        "context_budget",
        "config_error",
        "prepare_error",
        "cleanup_warning",
        "usage",
    ],
)
def test_model_result_messages_are_rendered_from_catalog(recording_console, code):
    _frontend().print_model_result(
        ModelSwitchView(code=code, model="example", reasoning="high", error_type="ValueError")
    )
    text = recording_console.export_text()
    assert text.strip()
    assert "adapter.model." not in text
    assert "{model}" not in text
    assert "{error_type}" not in text
    if code == "context_budget":
        assert "40,000" in text
        assert "token_budget <= 0" in text


def test_model_command_is_in_help_and_completion(recording_console):
    print_help()
    assert "/model" in recording_console.export_text()
    completions = list(V2CommandCompleter().get_completions(Document("/mo"), CompleteEvent()))
    assert [entry.text for entry in completions] == ["/model"]


@pytest.mark.asyncio
@pytest.mark.parametrize("keys,expected", [("\r", "high"), ("\x1b[A\r", "low"), ("\x1b", None)])
async def test_standalone_reasoning_menu_hides_display_and_handles_keyboard(
    recording_console, monkeypatch, keys, expected
):
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    hidden = []
    monkeypatch.setattr(selection.get_display(), "hide", lambda: hidden.append(True))
    with create_pipe_input() as pipe:

        def build(title, choices, default_index=0, **kwargs):
            assert hidden
            return build_select_app(title, choices, default_index, input=pipe, output=DummyOutput(), **kwargs)

        monkeypatch.setattr(adapter_module, "build_select_app", build)
        pipe.send_text(keys)
        view = ReasoningOptionsView(model=_models().models[0], options=("default", "low", "high"), selected="high")
        chosen = await asyncio.wait_for(_frontend().select_reasoning(view), timeout=5)
    assert chosen == expected


@pytest.mark.asyncio
async def test_standalone_reasoning_menu_non_tty_preserves_custom_names(recording_console, monkeypatch):
    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: False))
    ui = _frontend()
    prompts = []

    async def read(label="", **kwargs):
        prompts.append(label)
        return "2"

    monkeypatch.setattr(ui, "read_prompt", read)
    view = ReasoningOptionsView(
        model=_models().models[0], options=("default", "Quick pass"), default_reasoning="medium"
    )
    assert await ui.select_reasoning(view) == "Quick pass"
    assert "configured default (medium)" in prompts[0] and "Quick pass" in prompts[0]


@pytest.mark.parametrize("locale", ["en", "zh-CN"])
@pytest.mark.parametrize(
    "code",
    [
        "changed",
        "unchanged",
        "canceled",
        "unavailable",
        "busy",
        "paused",
        "images",
        "reasoning_unavailable",
        "context_budget",
        "config_error",
        "prepare_error",
        "cleanup_warning",
        "default_only",
        "invalid_option",
    ],
)
def test_effort_results_render_localized_messages(recording_console, monkeypatch, locale, code):
    monkeypatch.setattr(messages, "resolve_locale", lambda requested=None: locale)
    _frontend().print_model_result(
        ModelSwitchView(
            code=code,
            operation="effort",
            model="example",
            reasoning="high",
            error_type="ValueError",
            options=("default", "Quick pass", "high"),
        )
    )
    text = recording_console.export_text()
    assert text.strip() and "adapter." not in text
    assert "{" not in text and "}" not in text
    assert "model selection" not in text.lower() and "已切换到" not in text
    assert "/model" not in text
    if code == "invalid_option":
        assert "/effort" in text and "default" in text and "Quick pass" in text and "high" in text
    if code in {"changed", "unchanged", "cleanup_warning", "default_only"}:
        assert "example" in text and "high" in text
    if code == "changed":
        assert ("this process only" if locale == "en" else "仅当前进程") in text
    if code == "cleanup_warning":
        assert ("is now high" if locale == "en" else "已设为 high") in text
        assert ("cleanup" if locale == "en" else "清理") in text


def test_effort_command_is_in_help_and_completion(recording_console):
    print_help()
    assert "/effort [option]" in recording_console.export_text()
    completions = list(V2CommandCompleter().get_completions(Document("/EF"), CompleteEvent()))
    assert [entry.text for entry in completions] == ["/effort"]
