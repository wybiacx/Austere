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
from austere.tui.controls import V2CommandCompleter, build_select_app
from austere.tui.screens import print_help
from tests.helpers.tui_approval import _frontend, _TtyStdin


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
    assert captured["allow_approval_mode_cycle"] is False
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
    assert captured["allow_approval_mode_cycle"] is False


@pytest.mark.asyncio
async def test_non_tty_can_choose_model_with_shared_alias_and_multi_digit_index(recording_console, monkeypatch):
    monkeypatch.setattr(adapter_module.sys, "stdin", SimpleNamespace(isatty=lambda: False))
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
    monkeypatch.setattr(adapter_module.sys, "stdin", _TtyStdin())
    with create_pipe_input() as pipe:

        def build(title, choices, default_index=0, **kwargs):
            return build_select_app(title, choices, default_index, input=pipe, output=DummyOutput(), **kwargs)

        monkeypatch.setattr(adapter_module, "build_select_app", build)
        pipe.send_text(keys)
        result = await asyncio.wait_for(_frontend().select_model(_models()), timeout=5)
    assert (result.provider if result else None) == expected


@pytest.mark.asyncio
async def test_actual_reasoning_menu_pages_and_confirmation_can_cancel(recording_console, monkeypatch):
    monkeypatch.setattr(adapter_module.sys, "stdin", _TtyStdin())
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


def test_model_command_is_in_help_and_completion(recording_console):
    print_help()
    assert "/model" in recording_console.export_text()
    completions = list(V2CommandCompleter().get_completions(Document("/mo"), CompleteEvent()))
    assert [entry.text for entry in completions] == ["/model"]
