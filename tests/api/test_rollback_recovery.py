from __future__ import annotations

from dataclasses import replace

import pytest

import austere
from austere.app.runtime import rollback_recovery as recovery_module
from austere.core.llm import LLMFactory
from austere.core.persistence import SQLiteRunStore, restore_run
from tests.helpers.rollback import _prepare_pending_rollback
from tests.helpers.sdk_api import _FinalOnlyLLM


def _config(tmp_path):
    return austere.ClientConfig(
        provider="deepseek", workspace=tmp_path, run_store_path=tmp_path / "runs", memory_enabled=False
    )


@pytest.mark.asyncio
async def test_sdk_retries_abandoned_cleanup_without_reporting_rollback_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **_kwargs: _FinalOnlyLLM()))
    async with austere.Client(_config(tmp_path)) as client:
        _prepare_pending_rollback(client._runtime)

        def fail_index(_run_id, **_kwargs):
            raise OSError("index cleanup failed")

        with monkeypatch.context() as patch:
            patch.setattr(client._runtime.run_store, "repair_rollback_index", fail_index)
            abandoned = await client.abandon_rollback()
        assert abandoned.phase == "abandoned"
        assert any("index cleanup failed" in warning for warning in abandoned.warnings)
        before = client.history()

        cleaned = await client.retry_rollback()

        assert cleaned.phase == "abandoned" and not cleaned.pending
        assert cleaned.warnings == ()
        assert client.rollback_recovery() == cleaned
        assert client.history() == before
        assert client._runtime.retry_rollback().applied is False


@pytest.mark.asyncio
@pytest.mark.parametrize("has_error", [False, True])
async def test_sdk_abandoned_cleanup_keeps_errors_and_warnings(tmp_path, monkeypatch, has_error):
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **_kwargs: _FinalOnlyLLM()))
    async with austere.Client(_config(tmp_path)) as client:
        _prepare_pending_rollback(client._runtime)
        await client.abandon_rollback()
        result = client._runtime.retry_rollback()
        info = replace(result.recovery, errors=("cleanup failed",) if has_error else (), warnings=("cleanup warning",))
        result = replace(result, errors=info.errors, warnings=info.warnings, recovery=info)
        monkeypatch.setattr(client._runtime, "retry_rollback", lambda **_kwargs: result)
        if has_error:
            with pytest.raises(austere.AusterePersistenceError, match="cleanup failed") as error:
                await client.retry_rollback()
            assert "cleanup warning" in str(error.value)
        else:
            recovered = await client.retry_rollback()
            assert recovered.phase == "abandoned" and recovered.warnings == ("cleanup warning",)


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["committed", "abandoned"])
async def test_sdk_terminal_cleanup_preserves_unsaved_later_turn(tmp_path, monkeypatch, phase):
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **_kwargs: _FinalOnlyLLM()))
    async with austere.Client(replace(_config(tmp_path), autosave=False)) as client:
        _prepare_pending_rollback(client._runtime)
        if phase == "committed":
            await client.retry_rollback()
        else:
            await client.abandon_rollback()
        client._runtime.options.autosave = False  # the pending fixture enabled it to seed the recovery record
        await client.ask("unsaved after recovery")
        run_id = client.run_id
        assert client._dirty

        cleaned = await client.retry_rollback()

        assert cleaned.phase == phase
        assert client._dirty
        await client.new_run()
        await client.load_run(run_id)
        assert "unsaved after recovery" in [message.content for message in client.history().messages]


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["retry", "abandon"])
async def test_sdk_reload_exposes_and_resolves_pending_rollback(tmp_path, monkeypatch, action):
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **_kwargs: _FinalOnlyLLM()))
    async with austere.Client(_config(tmp_path)) as seed:
        operation = _prepare_pending_rollback(seed._runtime)
        run_id = seed.run_id

    async with austere.Client(_config(tmp_path)) as client:
        info = await client.load_run(run_id)
        recovery = client.rollback_recovery()
        assert isinstance(recovery, austere.RollbackRecoveryInfo)
        assert recovery.operation_id == operation.operation_id
        assert recovery.pending
        assert info.state == "incomplete"
        assert info.can_resume is False
        assert [warning.code for warning in info.warnings].count("rollback_pending") == 1
        with pytest.raises(austere.AustereStateError, match="retry_rollback"):
            await client.ask("must not land")
        with pytest.raises(austere.AustereStateError, match="retry_rollback"):
            await client.resume()
        for stream in (client.stream("must not land"), client.resume_stream()):
            with pytest.raises(austere.AustereStateError, match="retry_rollback"):
                async with stream:
                    pytest.fail("a pending rollback must fail before entering the stream")
        assert client._active is None
        assert [message.content for message in client.history().messages] == ["before", "after"]

        settled = await client.retry_rollback() if action == "retry" else await client.abandon_rollback()

        assert settled.phase == ("committed" if action == "retry" else "abandoned")
        assert not settled.pending
        assert client.rollback_recovery() == settled
        assert [message.content for message in client.history().messages] == (
            ["before"] if action == "retry" else ["before", "after"]
        )
        answer = await client.ask("continue")
        assert answer.answer == "ok"


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["retry", "abandon"])
async def test_sdk_recovery_translates_persistence_failure(tmp_path, monkeypatch, action):
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **_kwargs: _FinalOnlyLLM()))
    async with austere.Client(_config(tmp_path)) as client:
        _prepare_pending_rollback(client._runtime)

        def fail(**_kwargs):
            raise OSError("recovery write failed")

        monkeypatch.setattr(client._runtime, f"{action}_rollback", fail)
        with pytest.raises(austere.AusterePersistenceError, match="recovery write failed"):
            await client.retry_rollback() if action == "retry" else await client.abandon_rollback()
        assert client.rollback_recovery().pending


@pytest.mark.asyncio
async def test_sdk_committed_rollback_requires_reload_when_live_installation_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **_kwargs: _FinalOnlyLLM()))
    async with austere.Client(_config(tmp_path)) as client:
        _prepare_pending_rollback(client._runtime)

        def fail_install(*_args, **_kwargs):
            raise OSError("live installation failed")

        with monkeypatch.context() as patch:
            patch.setattr(recovery_module, "_install", fail_install)
            info = await client.retry_rollback()

        assert info.phase == "committed"
        assert any("reload required" in warning for warning in info.warnings)
        with pytest.raises(austere.AustereStateError, match="load_run"):
            await client.ask("must not land")
        assert client._active is None
        await client.load_run(client.run_id)
        assert [message.content for message in client.history().messages] == ["before"]
        assert (await client.ask("continue")).answer == "ok"


@pytest.mark.asyncio
@pytest.mark.parametrize("switch", ["new", "load", "reload"])
async def test_sdk_dirty_pending_run_can_switch_without_implicit_save(tmp_path, monkeypatch, switch):
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **_kwargs: _FinalOnlyLLM()))
    async with austere.Client(_config(tmp_path)) as client:
        target = await client.save_run()
        await client.new_run()
        await client.ask("existing conversation")
        operation = _prepare_pending_rollback(client._runtime)
        pending_run_id = client.run_id
        assert client._dirty
        with pytest.raises(austere.AusterePersistenceError):
            await client.save_run()
        original = client._runtime.run_store.load(pending_run_id)

        if switch == "new":
            info = await client.new_run()
            assert info.run_id != pending_run_id
        else:
            info = await client.load_run(target.run_id if switch == "load" else pending_run_id)
            assert info.run_id == (target.run_id if switch == "load" else pending_run_id)
        assert client._dirty is False
        durable = SQLiteRunStore(tmp_path / "runs")
        assert durable.rollback_operation(pending_run_id) == operation
        assert durable.load(pending_run_id) == original


@pytest.mark.asyncio
async def test_sdk_close_preserves_dirty_pending_run_and_recovery_plan(tmp_path, monkeypatch):
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **_kwargs: _FinalOnlyLLM()))
    async with austere.Client(_config(tmp_path)) as client:
        await client.ask("existing conversation")
        operation = _prepare_pending_rollback(client._runtime)
        run_id = client.run_id
        original = client._runtime.run_store.load(run_id)
        assert client._dirty

    durable = SQLiteRunStore(tmp_path / "runs")
    assert durable.rollback_operation(run_id) == operation
    assert durable.load(run_id) == original


@pytest.mark.asyncio
async def test_sdk_abandon_lost_acknowledgement_blocks_execution_until_reload(tmp_path, monkeypatch):
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **_kwargs: _FinalOnlyLLM()))
    async with austere.Client(_config(tmp_path)) as client:
        await client.ask("existing conversation")
        _prepare_pending_rollback(client._runtime)
        assert client._dirty
        original_abandon = client._runtime.run_store.abandon_rollback

        def lose_acknowledgement(operation, snapshot):
            original_abandon(operation, snapshot)
            raise OSError("abandon acknowledgement lost")

        with monkeypatch.context() as patch:
            patch.setattr(client._runtime.run_store, "abandon_rollback", lose_acknowledgement)
            with pytest.raises(austere.AusterePersistenceError, match="reload") as failure:
                await client.abandon_rollback()
        assert isinstance(failure.value.__cause__.__cause__, OSError)
        assert str(failure.value.__cause__.__cause__) == "abandon acknowledgement lost"

        assert client.rollback_recovery().phase == "abandoned"
        with pytest.raises(austere.AustereStateError, match="load_run"):
            await client.ask("must not land")
        assert client._active is None
        await client.load_run(client.run_id)
        durable = restore_run(SQLiteRunStore(tmp_path / "runs").load(client.run_id))
        reminders = [item for item in durable.history.items() if item.metadata.source == "rollback_recovery"]
        assert len(reminders) == 1
        assert reminders[0].metadata.reason == "abandoned"
        assert (await client.ask("continue")).answer == "ok"
