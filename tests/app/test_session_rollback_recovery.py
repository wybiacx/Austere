from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from austere.app.runtime import rollback_recovery as recovery_module
from austere.app.runtime.task_control import UserKillNotice
from austere.app.session import AgentSession
from austere.core.persistence.rollback_operation import RollbackPendingError, RollbackRecoveryInfo
from austere.core.runtime.plan import activate_plan_mode
from austere.core.runtime.rollback import RollbackPreview, RollbackResult
from austere.core.tools.implementations.shell import background as shell_background
from tests.helpers.repl_commands import _message_texts, _runtime
from tests.helpers.rollback import _prepare_pending_rollback


@pytest.mark.parametrize("blocker", ["pending", "turn", "model"])
@pytest.mark.parametrize("plan_active", [False, True])
def test_plan_exit_checks_recovery_and_busy_before_changing_state(tmp_path, blocker, plan_active):
    runtime = _runtime(tmp_path)
    if plan_active:
        activate_plan_mode(runtime.run.state, "keep this plan", entered_by="user")
    runtime.save_run()
    if blocker == "pending":
        _prepare_pending_rollback(runtime)
    session = AgentSession(runtime)
    session._turn_running = blocker == "turn"
    session._model_switching = blocker == "model"
    snapshot = runtime.snapshot()
    durable = runtime.run_store.load(runtime.run.id)

    result = session.exit_plan_mode()

    assert result.status == ("blocked" if plan_active else "noop")
    assert session.plan_mode_active() is plan_active
    assert runtime.snapshot().state == snapshot.state
    assert runtime.snapshot().history == snapshot.history
    assert runtime.run_store.load(runtime.run.id) == durable
    if blocker == "pending" and plan_active:
        assert "/rollback --retry" in result.message and "/rollback --abandon" in result.message


@pytest.mark.parametrize("phase", ["committed", "abandoned"])
def test_terminal_cleanup_retry_succeeds_without_discarding_current_notices(tmp_path, monkeypatch, phase):
    runtime = _runtime(tmp_path)
    _prepare_pending_rollback(runtime)
    session = AgentSession(runtime)

    def fail_index(_run_id, **_kwargs):
        raise OSError("index cleanup failed")

    with monkeypatch.context() as patch:
        patch.setattr(runtime.run_store, "repair_rollback_index", fail_index)
        first = session.retry_rollback() if phase == "committed" else session.abandon_rollback()
    assert first.status == "ok" and "index cleanup failed" in first.message
    assert runtime.rollback_recovery().phase == phase
    original_run = runtime.run
    original_history = tuple(runtime.history.items())
    notice = UserKillNotice(kind="shell", task_id="later-task", label="later work")
    runtime._user_kill_notices[(notice.kind, notice.task_id)] = notice

    result = session.retry_rollback()

    assert result.status == "ok"
    assert "cleanup" in result.message
    assert "rollback applied" not in result.message
    assert "pending kill notice" not in result.message
    assert "index cleanup failed" not in result.message
    assert runtime.run is original_run
    assert tuple(runtime.history.items()) == original_history
    assert runtime._user_kill_notices == {(notice.kind, notice.task_id): notice}
    assert runtime.rollback_recovery().phase == phase
    assert not runtime.rollback_recovery().warnings
    assert runtime.retry_rollback().applied is (phase == "committed")


@pytest.mark.parametrize("has_error", [False, True])
def test_abandoned_cleanup_preserves_errors_and_warnings(tmp_path, monkeypatch, has_error):
    runtime = _runtime(tmp_path)
    _prepare_pending_rollback(runtime)
    runtime.abandon_rollback()
    result = runtime.retry_rollback()
    result = replace(result, errors=("cleanup failed",) if has_error else (), warnings=("cleanup warning",))
    monkeypatch.setattr(runtime, "retry_rollback", lambda **_kwargs: result)

    response = AgentSession(runtime).retry_rollback()

    assert response.status == ("error" if has_error else "ok")
    assert "warning: cleanup warning" in response.message
    assert ("cleanup failed" in response.message) is has_error
    assert "rollback applied" not in response.message


@pytest.mark.asyncio
async def test_session_pending_rollback_blocks_input_and_new_rollback_target(tmp_path):
    runtime = _runtime(tmp_path)
    operation = _prepare_pending_rollback(runtime)
    session = AgentSession(runtime)
    events_before = list(runtime.run.events)

    submitted = await session.submit_message("must not land")
    resumed = await session.resume_current()
    replacement = session.rollback("other-checkpoint", restore_workspace=False)
    saved = session.save_run()

    assert submitted.status == resumed.status == replacement.status == saved.status == "blocked"
    assert "/rollback --retry" in submitted.message
    assert "/rollback --abandon" in replacement.message
    assert _message_texts(runtime.history) == ["before", "after"]
    assert runtime.run.events == events_before
    assert session.rollback_recovery().operation_id == operation.operation_id


@pytest.mark.asyncio
async def test_session_load_reports_pending_recovery_instead_of_completed_run(tmp_path):
    runtime = _runtime(tmp_path)
    _prepare_pending_rollback(runtime)
    loaded = AgentSession(_runtime(tmp_path))

    result = await loaded.load_run(runtime.run.id)

    assert result.status == "ok"
    assert "incomplete" in result.message
    assert "/rollback --retry" in result.message
    assert "nothing to resume" not in result.message
    assert loaded.can_resume() is False


@pytest.mark.parametrize("action", ["retry", "abandon"])
def test_session_recovery_resolves_durable_operation(tmp_path, action):
    runtime = _runtime(tmp_path)
    _prepare_pending_rollback(runtime)
    session = AgentSession(runtime)

    result = session.retry_rollback() if action == "retry" else session.abandon_rollback()

    assert result.status == "ok"
    assert session.rollback_recovery().phase == ("committed" if action == "retry" else "abandoned")
    if action == "retry":
        assert _message_texts(runtime.history) == ["before"]
    else:
        messages = _message_texts(runtime.history)
        assert len(messages) == 3
        assert messages[:2] == ["before", "after"]
        reminder = list(runtime.history.items())[-1]
        assert reminder.metadata.runtime_reminder
        assert reminder.metadata.source == "rollback_recovery"
        assert reminder.metadata.reason == "abandoned"


def test_session_retry_failure_reports_partial_file_progress(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    operation = _prepare_pending_rollback(runtime)
    recovery = RollbackRecoveryInfo(
        operation.operation_id,
        operation.checkpoint.checkpoint_id,
        "restoring",
        restored_paths=("restored.txt",),
        pending_paths=("pending.txt",),
        errors=("disk full",),
    )
    result = RollbackResult(
        preview=RollbackPreview(operation.checkpoint, ()),
        applied=False,
        restored_paths=recovery.restored_paths,
        errors=recovery.errors,
        recovery=recovery,
    )
    monkeypatch.setattr(runtime, "retry_rollback", lambda **_kwargs: result)

    response = AgentSession(runtime).retry_rollback()

    assert response.status == "error"
    assert "restored.txt" in response.message
    assert "pending.txt" in response.message
    assert "disk full" in response.message
    assert "/rollback --retry" in response.message
    assert "/rollback --abandon" in response.message


def test_session_success_preserves_cleanup_warning(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _prepare_pending_rollback(runtime)
    result = replace(runtime.retry_rollback(), warnings=("tool output cleanup failed",))
    monkeypatch.setattr(runtime, "retry_rollback", lambda **_kwargs: result)

    response = AgentSession(runtime).retry_rollback()

    assert response.status == "ok"
    assert "warning: tool output cleanup failed" in response.message


@pytest.mark.parametrize("action", ["retry", "abandon"])
def test_session_recovery_reuses_active_operation_guard(tmp_path, action):
    runtime = _runtime(tmp_path)
    operation = _prepare_pending_rollback(runtime)
    session = AgentSession(runtime)
    session._model_switching = True

    result = session.retry_rollback() if action == "retry" else session.abandon_rollback()

    assert result.status == "blocked"
    assert session.rollback_recovery() == operation.info()


@pytest.mark.asyncio
async def test_session_committed_rollback_with_stale_live_state_requires_reload(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _prepare_pending_rollback(runtime)
    session = AgentSession(runtime)

    def fail_install(*_args, **_kwargs):
        raise OSError("live installation failed")

    with monkeypatch.context() as patch:
        patch.setattr(recovery_module, "_install", fail_install)
        result = session.retry_rollback()

    assert result.status == "error"
    assert "rollback committed" in result.message
    assert f"/load {runtime.run.id}" in result.message
    assert _message_texts(runtime.history) == ["before", "after"]
    assert (await session.submit_message("must not land")).status == "blocked"
    assert (await session.resume_current()).status == "blocked"
    await session.load_run(runtime.run.id)
    assert _message_texts(runtime.history) == ["before"]


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["retry", "abandon"])
async def test_pending_recovery_defers_background_wake_without_consuming_notification(tmp_path, monkeypatch, action):
    runtime = _runtime(tmp_path)
    _prepare_pending_rollback(runtime)
    entry = shell_background.BackgroundTaskExit("finished-task", "work", 42, 0)
    marked = []
    monkeypatch.setattr(shell_background, "pending_exit_notifications", lambda _run_id: () if marked else (entry,))
    monkeypatch.setattr(shell_background, "mark_exit_notified", lambda ids: marked.extend(ids))
    session = AgentSession(runtime, background_wake=True)
    session.notify_wake()

    assert session.has_pending_background_wake() is False
    assert session._wake_event.is_set()
    assert marked == []
    waiter = asyncio.create_task(session.wait_for_background_wake())
    try:
        await asyncio.sleep(0)
        assert not waiter.done()
        result = session.retry_rollback() if action == "retry" else session.abandon_rollback()
        assert result.status == "ok"
        await asyncio.wait_for(waiter, timeout=1)
        assert session.has_pending_background_wake()
        assert marked == []
        assert runtime.begin_wake_turn() is runtime.run
        assert marked == [entry.task_id]
        assert session.has_pending_background_wake() is False
        assert any("finished-task" in text for text in _message_texts(runtime.history))
    finally:
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)


@pytest.mark.parametrize("failure_point", ["preview_rollback", "rollback"])
def test_session_rollback_reports_prepare_failure(tmp_path, monkeypatch, failure_point):
    runtime = _runtime(tmp_path)
    runtime.autosave = True
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")

    def fail(*_args, **_kwargs):
        raise OSError("rollback preparation failed")

    monkeypatch.setattr(runtime, failure_point, fail)
    result = AgentSession(runtime).rollback(checkpoint.checkpoint_id, restore_workspace=False)

    assert result.status == "error"
    assert "rollback preparation failed" in result.message


@pytest.mark.asyncio
async def test_session_abandon_lost_acknowledgement_requires_reload(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    _prepare_pending_rollback(runtime)
    session = AgentSession(runtime)
    original_abandon = runtime.run_store.abandon_rollback

    def lose_acknowledgement(operation, snapshot):
        original_abandon(operation, snapshot)
        raise OSError("abandon acknowledgement lost")

    with monkeypatch.context() as patch:
        patch.setattr(runtime.run_store, "abandon_rollback", lose_acknowledgement)
        result = session.abandon_rollback()

    assert result.status == "error"
    assert "rollback abandonment was saved" in result.message
    assert f"/load {runtime.run.id}" in result.message
    assert session.rollback_recovery().phase == "abandoned"
    with pytest.raises(RollbackPendingError):
        runtime.require_recovery_resolved()
    assert (await session.submit_message("must not land")).status == "blocked"
    assert (await session.resume_current()).status == "blocked"
    assert _message_texts(runtime.history) == ["before", "after"]

    await session.load_run(runtime.run.id)
    runtime.require_recovery_resolved()
    assert session.rollback_recovery().phase == "abandoned"
    assert _message_texts(runtime.history)[:2] == ["before", "after"]
    reminders = [item for item in runtime.history.items() if item.metadata.source == "rollback_recovery"]
    assert len(reminders) == 1
    assert reminders[0].metadata.reason == "abandoned"


def test_session_abandon_reports_unconfirmed_restoration_paths(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    recovery = RollbackRecoveryInfo(
        "operation", "checkpoint", "abandoned", restored_paths=("restored.txt",), pending_paths=("unconfirmed.txt",)
    )
    monkeypatch.setattr(runtime, "abandon_rollback", lambda: recovery)

    result = AgentSession(runtime).abandon_rollback()

    assert result.status == "ok"
    assert "- restored: restored.txt" in result.message
    assert "- restoration not confirmed: unconfirmed.txt" in result.message
    assert "pending" not in result.message
