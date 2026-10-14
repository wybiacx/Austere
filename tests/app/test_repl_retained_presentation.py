import pytest

from austere.app.repl import _handle_command as dispatch_command
from austere.app.repl import _load_for_resume
from austere.app.session import AgentSession, ClearConversationResult
from tests.helpers.llm_messages import llm_from_dict
from tests.helpers.repl_commands import RecordingReplUI, _handle_command, _runtime


class RetainedUI(RecordingReplUI):
    def __init__(self, scope="conversation"):
        super().__init__()
        self.actions = []
        self.scope = scope
        self.draft = None

    def replace_transcript(self, view):
        self.actions.append(("replace", view))

    def print_info(self, message):
        super().print_info(message)
        self.actions.append(("info", message))

    async def select_rollback_scope(self, _view):
        return self.scope

    def prefill_input(self, text):
        self.draft = text


def _message(runtime, text):
    runtime.history.append_message(llm_from_dict({"role": "user", "content": text}))


@pytest.mark.asyncio
async def test_resume_replaces_before_showing_load_notices(tmp_path):
    saved = _runtime(tmp_path)
    _message(saved, "saved")
    snapshot = saved.save_run()
    runtime = _runtime(tmp_path)
    _message(runtime, "obsolete")
    ui = RetainedUI()
    result = await _load_for_resume(AgentSession(runtime), snapshot.run_id, ui)
    assert result.status not in {"not_found", "error"}
    kind, view = ui.actions[0]
    assert kind == "replace"
    assert any("saved" in getattr(entry, "text", "") for entry in view.entries)
    assert not any("obsolete" in getattr(entry, "text", "") for entry in view.entries)
    assert ui.actions[1][0] == "info"


@pytest.mark.asyncio
async def test_missing_resume_preserves_display(tmp_path):
    ui = RetainedUI()
    result = await _load_for_resume(AgentSession(_runtime(tmp_path)), "missing", ui)
    assert result.status == "not_found"
    assert not ui.actions
    assert ui.error_messages


@pytest.mark.asyncio
async def test_clear_resets_display_before_confirmation(tmp_path):
    runtime = _runtime(tmp_path)
    _message(runtime, "old")
    ui = RetainedUI()
    await _handle_command("/clear", runtime, ui)
    assert ui.actions[0] == ("replace", None)
    assert ui.actions[1][0] == "info"
    assert "cleared" in ui.actions[1][1]


class HomeUI(RetainedUI):
    def reset_conversation(self, status):
        self.actions.append(("home", status))
        return True


@pytest.mark.asyncio
async def test_clear_restores_home_without_confirmation(tmp_path):
    runtime = _runtime(tmp_path)
    _message(runtime, "old")
    old_id = runtime.run.id
    session = AgentSession(runtime, model="current-model", reasoning="high", mcp_enabled=True)
    ui = HomeUI()
    await dispatch_command("/clear", session, ui)
    assert runtime.run.id != old_id
    assert ui.actions == [("home", session.status())]
    assert ui.info_messages == []
    assert session.status().model == "current-model"
    assert session.status().reasoning == "high"
    assert session.status().mcp_enabled


@pytest.mark.asyncio
async def test_clear_home_keeps_notice_but_not_confirmation(tmp_path, monkeypatch):
    session = AgentSession(_runtime(tmp_path))
    note = "note: pending kill notice was dropped"
    monkeypatch.setattr(
        session,
        "clear_conversation",
        lambda: ClearConversationResult("ok", f"conversation cleared.\n{note}", notice=note),
    )
    ui = HomeUI()
    await dispatch_command("/clear", session, ui)
    assert ui.actions == [("home", session.status()), ("info", note)]


@pytest.mark.asyncio
async def test_clear_unsupported_home_falls_back_to_text(tmp_path):
    class TextUI(RetainedUI):
        def reset_conversation(self, _status):
            return False

    ui = TextUI()
    await _handle_command("/clear", _runtime(tmp_path), ui)
    assert ui.actions == [("replace", None), ("info", "conversation cleared.")]


@pytest.mark.asyncio
async def test_clear_blocked_preserves_display_and_attachments(tmp_path):
    runtime = _runtime(tmp_path)
    _message(runtime, "old")
    old_id = runtime.run.id
    session = AgentSession(runtime)
    session._model_switching = True
    ui = HomeUI()
    attachment = object()
    pending = [attachment]
    await dispatch_command("/clear", session, ui, pending_attachments=pending)
    assert runtime.run.id == old_id
    assert pending == [attachment]
    assert all(kind == "info" for kind, _value in ui.actions)
    assert ui.info_messages == ["model selection is being changed"]


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["conversation", None])
async def test_rollback_replaces_only_on_success_and_preserves_draft(tmp_path, scope):
    runtime = _runtime(tmp_path)
    runtime.options.autosave = True
    _message(runtime, "before")
    assert runtime.create_run_checkpoint(kind="turn_start") is not None
    _message(runtime, "rolled back draft")
    ui = RetainedUI(scope)
    await _handle_command("/rollback --last-turn", runtime, ui)
    replacements = [view for kind, view in ui.actions if kind == "replace"]
    if scope is None:
        assert replacements == []
        assert ui.draft is None
    else:
        assert len(replacements) == 1
        texts = [getattr(entry, "text", "") for entry in replacements[0].entries]
        assert "before" in texts
        assert "rolled back draft" not in texts
        assert ui.draft == "rolled back draft"
