from __future__ import annotations

from types import SimpleNamespace

import pytest

from austere.app.repl import _handle_command
from austere.app.session import ModelSwitchResult
from austere.app.views import ModelRow, ModelsView, ModelSwitchView, ReasoningOptionsView


class Session:
    def __init__(self):
        self.calls = []
        self.issue = ""
        self.model = "old"
        self.reasoning = "medium"

    def models_view(self):
        return ModelsView(models=(ModelRow("provider", "alias", "actual"),), issue=self.issue)

    def reasoning_options_view(self, provider, model):
        assert (provider, model) == ("provider", "alias")
        return ReasoningOptionsView(model=self.models_view().models[0], options=("default", "high"))

    def preview_model(self, provider, model, option):
        return ModelSwitchView(code="preview", model="actual", reasoning=option, provider=provider)

    async def set_model(self, provider, model, option):
        self.calls.append((provider, model, option))
        self.model, self.reasoning = "actual", option
        return ModelSwitchResult("ok", view=ModelSwitchView(code="changed", model=self.model, reasoning=option))

    def status(self):
        return SimpleNamespace(model=self.model, reasoning=self.reasoning)


class UI:
    def __init__(self, cancel=""):
        self.cancel = cancel
        self.results = []
        self.status = None
        self.confirmed = []

    async def select_model(self, view):
        return None if self.cancel == "model" else view.models[0]

    async def select_reasoning(self, view):
        return None if self.cancel == "reasoning" else "high"

    async def confirm_model(self, view):
        self.confirmed.append(view)
        return self.cancel != "confirm"

    def print_model_result(self, view):
        self.results.append(view)

    def apply_status(self, status):
        self.status = status

    def print_blank(self):
        pass


@pytest.mark.asyncio
async def test_model_command_commits_only_after_confirmation_and_refreshes_status():
    session, ui = Session(), UI()
    assert await _handle_command("/MODEL", session, ui) is None
    assert session.calls == [("provider", "alias", "high")]
    assert ui.confirmed[0].model == "actual" and ui.confirmed[0].provider == "provider"
    assert ui.results[-1].code == "changed"
    assert (ui.status.model, ui.status.reasoning) == ("actual", "high")


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["model", "reasoning", "confirm"])
async def test_cancel_at_each_stage_preserves_selection(stage):
    session, ui = Session(), UI(stage)
    await _handle_command("/model", session, ui)
    assert session.calls == []
    assert session.model == "old" and session.reasoning == "medium"
    assert ui.results[-1].code == "canceled"


@pytest.mark.asyncio
async def test_unavailable_and_extra_arguments_do_not_open_the_menu():
    session, ui = Session(), UI()
    session.issue = "unavailable"
    await _handle_command("/model", session, ui)
    assert ui.results[-1].code == "unavailable"
    await _handle_command("/model arbitrary", session, ui)
    assert ui.results[-1].code == "usage"
    assert not session.calls and not ui.confirmed


@pytest.mark.asyncio
async def test_selection_exception_is_redacted(monkeypatch):
    session, ui = Session(), UI()

    async def failed(_view):
        raise RuntimeError("sensitive-provider-data")

    monkeypatch.setattr(ui, "select_model", failed)
    await _handle_command("/model", session, ui)
    assert not session.calls
    assert ui.results[-1].code == "prepare_error"
    assert ui.results[-1].error_type == "RuntimeError"
    assert "sensitive-provider-data" not in repr(ui.results)
