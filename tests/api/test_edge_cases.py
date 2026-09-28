from __future__ import annotations

import asyncio

import pytest

import austere
import austere.api
from austere.app.runtime import AgentRuntimeV2
from austere.core.llm import LLMFactory, StreamChunk
from tests.api.test_interactions import ToolThenAnswer
from tests.helpers.sdk_api import _FinalOnlyLLM


def config(tmp_path, **kwargs):
    return austere.ClientConfig(provider="deepseek", workspace=tmp_path, run_store="memory", **kwargs)


def test_public_exports_are_consistent():
    assert set(austere.__all__) == set(austere.api.__all__)
    assert all(getattr(austere, name) is getattr(austere.api, name) for name in austere.__all__)
    assert not hasattr(austere, "AskResult")


@pytest.mark.asyncio
async def test_repeated_cancellation_still_waits_for_owned_cleanup(monkeypatch, tmp_path):
    entered, cleaning, release, exited = (asyncio.Event() for _ in range(4))

    class DelayedCleanupLLM:
        async def generate_stream(self, messages, tools=None):
            try:
                entered.set()
                yield StreamChunk(delta_type="text", text="partial")
                await asyncio.Event().wait()
            finally:
                cleaning.set()
                await release.wait()
                exited.set()

    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: DelayedCleanupLLM()))
    async with austere.Client(config(tmp_path)) as client:
        task = asyncio.create_task(client.ask("hello"))
        await entered.wait()
        task.cancel()
        await cleaning.wait()
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert exited.is_set()
        assert not client.request_stop()


@pytest.mark.asyncio
async def test_new_run_preserves_history_when_save_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: _FinalOnlyLLM()))

    def fail_save(self):
        raise OSError("test store unavailable")

    async with austere.Client(config(tmp_path, autosave=False)) as client:
        await client.ask("keep me")
        previous = client.run_id
        monkeypatch.setattr(AgentRuntimeV2, "save_run", fail_save)
        with pytest.raises(austere.AusterePersistenceError):
            await client.new_run()
        assert client.run_id == previous
        assert client.history().messages[0].content == "keep me"
        await client.new_run(discard_unsaved=True)
        assert client.run_id != previous
        assert client.history().messages == []


@pytest.mark.asyncio
async def test_approval_cancel_overrides_continue(monkeypatch, tmp_path):
    llm = ToolThenAnswer("write_file", {"file_path": "blocked.txt", "content": "no"})
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: llm))

    async def cancel(request):
        return austere.ApprovalDecision("cancel")

    result = await austere.ask("write", config=config(tmp_path, on_denied="continue", max_steps=15), on_approval=cancel)
    assert result.finish_reason == "approval_canceled"
    assert llm.count == 1
    assert not (tmp_path / "blocked.txt").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("selected", [("missing",), ("1", "2"), ("1", "1")])
async def test_invalid_question_answers_fail_closed(monkeypatch, tmp_path, selected):
    llm = ToolThenAnswer("ask_user_question", {"questions": [{"text": "Which?", "choices": ["A", "B"]}]})
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: llm))

    async def answer(request):
        return austere.QuestionResponse({request.questions[0].id: austere.QuestionAnswer(selected)})

    with pytest.raises(austere.AustereExecutionError) as caught:
        await austere.ask("choose", config=config(tmp_path), on_question=answer)
    assert caught.value.code == "interaction_error"
    assert llm.count == 1


@pytest.mark.asyncio
async def test_resume_stream_and_clients_are_isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: _FinalOnlyLLM()))
    common = dict(provider="deepseek", workspace=tmp_path, run_store_path=tmp_path / "runs.sqlite")
    async with austere.Client(austere.ClientConfig(**common, max_steps=1)) as client:
        paused = await client.ask("first")
        assert paused.can_resume
        await client.save_run()
    async with austere.Client(austere.ClientConfig(**common)) as client, austere.Client(config(tmp_path)) as other:
        await client.load_run(paused.run_id)
        async with client.resume_stream() as turn:
            events = [e async for e in turn]
            resumed = await turn.result()
        independent = await other.ask("other")
        assert resumed.status == "completed"
        assert events[-1].result is resumed
        assert resumed.run_id != independent.run_id
        assert client.history().messages[0].content == "first"
        assert other.history().messages[0].content == "other"


@pytest.mark.asyncio
async def test_pre_delta_retry_updates_attempt_without_reset(monkeypatch, tmp_path):
    from austere.core.llm.errors import LLMProviderStreamError

    class SetupRetryLLM:
        count = 0

        async def generate_stream(self, messages, tools=None):
            self.count += 1
            if self.count == 1:
                raise LLMProviderStreamError("busy", error_type="overloaded_error")
            yield StreamChunk(delta_type="text", text="ok")
            yield StreamChunk(delta_type="done")

    llm = SetupRetryLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: llm))
    async with austere.Client(config(tmp_path, retry_delays=[0.001])) as client:
        async with client.stream("hello") as turn:
            events = [e async for e in turn]
    assert not any(e.type == "text_reset" for e in events)
    assert [e.attempt for e in events if e.type == "text_delta"] == [2]


@pytest.mark.asyncio
async def test_start_cancellation_closes_partial_runtime(monkeypatch, tmp_path):
    entered, closed = asyncio.Event(), asyncio.Event()

    class StartingRuntime:
        async def start(self, **kwargs):
            entered.set()
            await asyncio.Event().wait()

        async def close(self):
            closed.set()

    monkeypatch.setattr("austere.api.client.build_headless_runtime", lambda _: StartingRuntime())
    client = austere.Client(config(tmp_path))
    task = asyncio.create_task(client.start())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed.is_set()
    assert client.run_id is None
    await client.close()
