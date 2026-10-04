from __future__ import annotations

from types import SimpleNamespace

import pytest

from austere.app.repl import _handle_command
from austere.app.session import ModelSwitchResult
from austere.app.views import ModelRow, ModelsView, ModelSwitchView, ReasoningOptionsView


class Session:
    def __init__(self):
        self.current = ModelRow("active", "alias", "actual-model", current=True)
        self.calls = []
        self.issue = ""
        self.options_issue = ""
        self.options = ("default", "high", "Quick pass", "two  spaces", "off")
        self.selected = "default"
        self.accepts_native = False
        self.reasoning = "medium"
        self.result_code = "changed"

    def models_view(self, *, effort=False):
        return ModelsView(
            models=(ModelRow("other", "alias", "actual-model"), self.current),
            reasoning=self.reasoning,
            issue=self.issue,
        )

    def reasoning_options_view(self, provider, model):
        assert (provider, model) == (self.current.provider, self.current.model)
        return ReasoningOptionsView(
            model=self.current,
            options=self.options,
            selected=self.selected,
            accepts_native=self.accepts_native,
            default_reasoning="medium",
            issue=self.options_issue,
            error_type="ValueError" if self.options_issue else "",
        )

    async def set_model(self, provider, model, option):
        self.calls.append((provider, model, option))
        if self.result_code in {"changed", "cleanup_warning"}:
            self.selected = option
            self.reasoning = "medium" if option == "default" else "none" if option == "off" else option
        if self.result_code == "unchanged":
            status = "noop"
        elif self.result_code in {"changed", "cleanup_warning"}:
            status = "ok"
        else:
            status = "error"
        return ModelSwitchResult(
            status,
            view=ModelSwitchView(
                code=self.result_code,
                provider=provider,
                model=self.current.model_name,
                reasoning=self.reasoning,
                error_type="ValueError" if status == "error" else "",
            ),
        )

    def status(self):
        return SimpleNamespace(model=self.current.model_name, reasoning=self.reasoning)


class UI:
    def __init__(self, selection="high"):
        self.selection = selection
        self.menus = []
        self.results = []
        self.status = None
        self.blank_count = 0

    async def select_model(self, view):
        pytest.fail("/effort must not open the model menu")

    async def confirm_model(self, view):
        pytest.fail("/effort must not require confirmation")

    async def select_reasoning(self, view):
        self.menus.append(view)
        return self.selection

    def print_model_result(self, view):
        self.results.append(view)

    def apply_status(self, status):
        self.status = status

    def print_blank(self):
        self.blank_count += 1


@pytest.mark.asyncio
async def test_menu_selects_current_model_without_model_menu_or_confirmation():
    session, ui = Session(), UI()
    assert await _handle_command("/EFFORT   ", session, ui) is None
    assert session.calls == [("active", "alias", "high")]
    assert ui.menus[0].model == session.current
    assert ui.menus[0].selected == "default"
    assert ui.menus[0].default_reasoning == "medium"
    assert ui.results[-1].operation == "effort"
    assert ui.results[-1].code == "changed"
    assert (ui.status.model, ui.status.reasoning) == ("actual-model", "high")
    assert ui.blank_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("option", ["high", "Quick pass", "two  spaces", "off", "default"])
async def test_direct_option_preserves_name_and_skips_menu(option):
    session, ui = Session(), UI()
    await _handle_command(f"  /effort   {option}  ", session, ui)
    assert session.calls == [("active", "alias", option)]
    assert not ui.menus
    assert ui.results[-1].code == "changed"
    assert ui.status.reasoning == session.reasoning
    if option == "off":
        assert ui.status.reasoning == "none"


@pytest.mark.asyncio
@pytest.mark.parametrize("option", ["xhigh", "future-value", "HIGH"])
async def test_native_input_does_not_require_menu_membership(option):
    session, ui = Session(), UI()
    session.accepts_native = True
    await _handle_command(f"/effort {option}", session, ui)
    assert session.calls == [("active", "alias", option)]
    assert ui.results[-1].reasoning_unverified
    assert not ui.menus


@pytest.mark.asyncio
@pytest.mark.parametrize("option", ["high extra", "'high'", '"high"'])
async def test_native_input_still_rejects_invalid_tokens(option):
    session, ui = Session(), UI()
    session.accepts_native = True
    await _handle_command(f"/effort {option}", session, ui)
    assert not session.calls
    assert ui.results[-1].code == "invalid_option"


@pytest.mark.asyncio
async def test_menu_cancellation_does_not_change_settings():
    session, ui = Session(), UI(None)
    await _handle_command("/effort", session, ui)
    assert not session.calls
    assert ui.results[-1].code == "canceled"
    assert ui.results[-1].operation == "effort"
    assert ui.status.reasoning == "medium" and ui.blank_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("option", ["HIGH", "quick pass", "none", "high extra", '"Quick pass"'])
async def test_invalid_option_lists_exact_available_options_without_submission(option):
    session, ui = Session(), UI()
    await _handle_command(f"/effort {option}", session, ui)
    assert not session.calls and not ui.menus
    view = ui.results[-1]
    assert view.code == "invalid_option" and view.operation == "effort"
    assert view.options == session.options
    assert (view.model, view.reasoning) == ("actual-model", "medium")
    assert ui.status.reasoning == "medium" and ui.blank_count == 0


@pytest.mark.asyncio
async def test_default_only_skips_menu_but_explicit_default_uses_switch_path():
    session, ui = Session(), UI()
    session.options = ("default",)
    await _handle_command("/effort", session, ui)
    assert ui.results[-1].code == "default_only"
    assert ui.results[-1].reasoning == "medium"
    assert not session.calls and not ui.menus
    session.result_code = "unchanged"
    await _handle_command("/effort default", session, ui)
    assert session.calls == [("active", "alias", "default")]
    assert ui.results[-1].code == "unchanged"
    await _handle_command("/effort high", session, ui)
    assert ui.results[-1].code == "invalid_option"
    assert ui.results[-1].options == ("default",)
    assert len(session.calls) == 1 and not ui.menus


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["/effort", "/effort high"])
@pytest.mark.parametrize("issue", ["unavailable", "busy", "paused"])
async def test_blocked_session_never_opens_menu_or_submits(command, issue):
    session, ui = Session(), UI()
    session.issue = issue
    await _handle_command(command, session, ui)
    assert not session.calls and not ui.menus
    assert ui.results[-1].code == issue and ui.results[-1].operation == "effort"
    assert ui.status.reasoning == "medium" and ui.blank_count == 0


@pytest.mark.asyncio
async def test_option_query_error_preserves_error_type_and_does_not_submit():
    session, ui = Session(), UI()
    session.options_issue = "config_error"
    await _handle_command("/effort", session, ui)
    assert not session.calls and not ui.menus
    assert ui.results[-1].code == "config_error"
    assert ui.results[-1].error_type == "ValueError"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code",
    [
        "unchanged",
        "busy",
        "paused",
        "images",
        "reasoning_unavailable",
        "config_error",
        "prepare_error",
        "cleanup_warning",
    ],
)
async def test_switch_outcomes_remain_truthful_and_refresh_status(code):
    session, ui = Session(), UI()
    session.result_code = code
    await _handle_command("/effort high", session, ui)
    assert session.calls == [("active", "alias", "high")]
    assert ui.results[-1].code == code and ui.results[-1].operation == "effort"
    assert ui.status.reasoning == ("high" if code == "cleanup_warning" else "medium")
    assert ui.blank_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["models_view", "reasoning_options_view", "select_reasoning", "set_model"])
@pytest.mark.parametrize(
    "error,code", [(RuntimeError, "prepare_error"), (EOFError, "canceled"), (KeyboardInterrupt, "canceled")]
)
async def test_exceptions_are_redacted_and_interruptions_preserve_settings(monkeypatch, stage, error, code):
    session, ui = Session(), UI()

    def fail(*args, **kwargs):
        raise error("sensitive-provider-data")

    async def async_fail(*args):
        fail()

    target = ui if stage == "select_reasoning" else session
    monkeypatch.setattr(target, stage, async_fail if stage in {"select_reasoning", "set_model"} else fail)
    await _handle_command("/effort", session, ui)
    assert not session.calls
    assert ui.results[-1].code == code and ui.results[-1].operation == "effort"
    if code == "prepare_error":
        assert ui.results[-1].error_type == "RuntimeError"
    assert "sensitive-provider-data" not in repr(ui.results)
    assert ui.status.reasoning == "medium" and ui.blank_count == 0
