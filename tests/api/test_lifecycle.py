from __future__ import annotations

import asyncio

import pytest

from austere import (
    AustereExecutionError,
    AusterePersistenceError,
    AustereRunNotFoundError,
    AustereStateError,
    Client,
    ClientConfig,
)
from austere.core.llm import LLMFactory
from austere.core.persistence import InMemoryRunStore, SQLiteRunStore
from tests.helpers.sdk_api import BlockingLLM, _FinalOnlyLLM


def config(tmp_path, **kwargs):
    return ClientConfig(provider="deepseek", workspace=tmp_path, run_store="memory", **kwargs)


@pytest.mark.asyncio
async def test_stop_and_concurrent_operations(monkeypatch, tmp_path):
    llm = BlockingLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: llm))
    async with Client(config(tmp_path)) as client:
        task = asyncio.create_task(client.ask("hello"))
        await llm.entered.wait()
        for operation in (client.ask("second"), client.load_run("missing"), client.new_run(), client.resume()):
            with pytest.raises(AustereStateError):
                await operation
        assert client.request_stop()
        result = await task
        assert result.status == "stopped"
        assert result.finish_reason == "user_stop"
        assert result.answer.startswith("partial")
        assert llm.exited.is_set()
        assert not client.request_stop()
        assert client.history().messages


@pytest.mark.asyncio
async def test_timeout_returns_partial_and_does_not_leave_execution(monkeypatch, tmp_path):
    llm = BlockingLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: llm))
    async with Client(config(tmp_path)) as client:
        result = await client.ask("hello", timeout=0.05)
        assert result.finish_reason == "timeout"
        assert result.status == "stopped"
        assert llm.exited.is_set()
        assert not client.request_stop()


@pytest.mark.asyncio
async def test_external_cancel_propagates_after_cleanup(monkeypatch, tmp_path):
    llm = BlockingLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: llm))
    async with Client(config(tmp_path)) as client:
        task = asyncio.create_task(client.ask("hello"))
        await llm.entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert llm.exited.is_set()
        assert not client.request_stop()
        await client.new_run()


@pytest.mark.asyncio
async def test_close_stops_active_turn_and_is_terminal(monkeypatch, tmp_path):
    llm = BlockingLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: llm))
    client = Client(config(tmp_path))
    await client.start()
    task = asyncio.create_task(client.ask("hello"))
    await llm.entered.wait()
    await client.close()
    await client.close()
    assert (await task).finish_reason == "client_closed"
    assert llm.exited.is_set()
    with pytest.raises(AustereStateError):
        await client.start()


@pytest.mark.asyncio
async def test_unexpected_lifecycle_end_is_an_execution_error_not_client_closed(monkeypatch, tmp_path):
    llm = BlockingLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: llm))
    client = Client(config(tmp_path))
    await client.start()
    task = asyncio.create_task(client.ask("hello"))
    await llm.entered.wait()
    # Stands in for a failure that tears down the lifecycle task without close().
    client._lifecycle_task.cancel()
    with pytest.raises(AustereExecutionError) as raised:
        await asyncio.wait_for(task, 10)
    assert raised.value.code == "execution_error"
    partial = raised.value.partial_result
    assert (partial.status, partial.finish_reason) == ("error", "execution_error")
    assert llm.exited.is_set()
    await asyncio.gather(client.close(), return_exceptions=True)


@pytest.mark.asyncio
async def test_saved_run_resume_and_separate_history(monkeypatch, tmp_path):
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: _FinalOnlyLLM()))
    common = dict(provider="deepseek", workspace=tmp_path, run_store_path=tmp_path / "runs.sqlite", autosave=False)
    async with Client(ClientConfig(**common, max_steps=1)) as client:
        result = await client.ask("first")
        assert result.status == "paused"
        assert result.finish_reason == "step_limit"
        assert result.can_resume
        saved = await client.save_run()
    async with Client(ClientConfig(**common)) as client:
        info = await client.load_run(saved.run_id)
        assert info.can_resume
        result = await client.resume()
        assert result.answer == "ok"
        assert [m.role for m in result.messages] == ["assistant"]
        assert [m.role for m in client.history().messages] == ["user", "assistant"]
        with pytest.raises(AustereStateError):
            await client.resume()
        second = await client.ask("second")
        assert [m.content for m in second.messages] == ["second", "ok"]
        assert len(client.history().messages) == 4
        with pytest.raises(AustereRunNotFoundError):
            await client.load_run("missing")


@pytest.mark.asyncio
async def test_errors_carry_partial_result(monkeypatch, tmp_path):
    class BrokenLLM:
        async def generate_stream(self, messages, tools=None):
            raise ValueError("broken fake provider")
            yield

    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: BrokenLLM()))
    async with Client(config(tmp_path)) as client:
        with pytest.raises(AustereExecutionError) as caught:
            await client.ask("hello")
        assert caught.value.partial_result.status == "error"
        assert caught.value.partial_result.messages[0].content == "hello"
        assert caught.value.run_id == client.run_id


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["memory", "sqlite"])
async def test_load_missing_run_has_the_same_sdk_error(monkeypatch, tmp_path, backend):
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: _FinalOnlyLLM()))
    cfg = ClientConfig(provider="deepseek", workspace=tmp_path, run_store=backend, run_store_path=tmp_path / "runs")
    async with Client(cfg) as client:
        original_run_id = client.run_id
        with pytest.raises(AustereRunNotFoundError) as caught:
            await client.load_run("missing")
        assert isinstance(caught.value.__cause__, FileNotFoundError)
        assert client.run_id == original_run_id


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["memory", "sqlite"])
async def test_non_missing_storage_key_error_is_not_run_not_found(monkeypatch, tmp_path, backend):
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: _FinalOnlyLLM()))
    failure = KeyError("malformed snapshot field")

    def broken_load(self, run_id):
        raise failure

    store_type = InMemoryRunStore if backend == "memory" else SQLiteRunStore
    monkeypatch.setattr(store_type, "load", broken_load)
    cfg = ClientConfig(provider="deepseek", workspace=tmp_path, run_store=backend, run_store_path=tmp_path / "runs")
    async with Client(cfg) as client:
        with pytest.raises(AusterePersistenceError) as caught:
            await client.load_run("broken")
        assert caught.value.__cause__ is failure


@pytest.mark.parametrize("backend", ["memory", "sqlite"])
def test_run_store_missing_id_raises_file_not_found(tmp_path, backend):
    store = InMemoryRunStore() if backend == "memory" else SQLiteRunStore(tmp_path / "runs")
    with pytest.raises(FileNotFoundError, match="missing"):
        store.load("missing")
