from __future__ import annotations

import asyncio

import pytest

from austere import AustereExecutionError, AustereRunNotFoundError, AustereStateError, Client, ClientConfig
from austere.core.llm import LLMFactory, StreamChunk
from tests.helpers.sdk_api import _FinalOnlyLLM


class BlockingLLM:
    def __init__(self):
        self.entered = asyncio.Event()
        self.exited = asyncio.Event()

    async def generate_stream(self, messages, tools=None):
        try:
            yield StreamChunk(delta_type="text", text="partial")
            self.entered.set()
            await asyncio.Event().wait()
        finally:
            self.exited.set()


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
