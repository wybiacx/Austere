from __future__ import annotations

import asyncio

import pytest

import austere
from austere.app.runtime import AgentRuntimeV2
from austere.core.llm import LLMFactory
from tests.helpers.rollback import _prepare_pending_rollback
from tests.helpers.sdk_api import BlockingLLM, ToolThenAnswer, _FinalOnlyLLM


def _config(tmp_path, **overrides):
    return austere.ClientConfig(
        provider="deepseek", workspace=tmp_path, run_store="memory", read_settings=False, **overrides
    )


def _install(monkeypatch, llm) -> None:
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))


@pytest.mark.asyncio
async def test_lifecycle_states_and_last_outcome(monkeypatch, tmp_path):
    _install(monkeypatch, _FinalOnlyLLM())
    client = austere.Client(_config(tmp_path))
    assert client.status() == austere.ClientStatus("not_started")

    async with client:
        idle = client.status()
        assert (idle.state, idle.run_id, idle.turn_id, idle.last_finish_reason) == ("idle", client.run_id, None, None)
        result = await client.ask("hello")
        after = client.status()

    assert (after.state, after.last_status, after.last_finish_reason) == ("idle", "completed", "final_answer")
    assert after.can_resume == result.can_resume
    closed = client.status()
    assert (closed.state, closed.run_id, closed.last_finish_reason) == ("closed", None, "final_answer")


@pytest.mark.asyncio
async def test_starting_state(monkeypatch, tmp_path):
    _install(monkeypatch, _FinalOnlyLLM())
    release = asyncio.Event()
    original_start = AgentRuntimeV2.start

    async def slow_start(self, *args, **kwargs):
        await release.wait()
        return await original_start(self, *args, **kwargs)

    monkeypatch.setattr(AgentRuntimeV2, "start", slow_start)
    client = austere.Client(_config(tmp_path))
    starting = asyncio.create_task(client.start())
    await asyncio.sleep(0)
    assert client.status().state == "starting"
    release.set()
    await starting
    assert client.status().state == "idle"
    await client.close()


@pytest.mark.asyncio
async def test_running_turn_reports_id_and_trigger(monkeypatch, tmp_path):
    llm = BlockingLLM()
    _install(monkeypatch, llm)

    async with austere.Client(_config(tmp_path)) as client:
        async with client.stream("hello") as turn:
            started = await anext(turn)
            await llm.entered.wait()
            status = client.status()
            assert started.type == "turn_started" and started.trigger == "message"
            assert (status.state, status.turn_id, status.turn_trigger) == ("running", started.turn_id, "message")
            turn.request_stop()
            result = await turn.result()

        assert client.status().last_finish_reason == result.finish_reason == "user_stop"


@pytest.mark.asyncio
async def test_plan_trigger_and_plan_mode(monkeypatch, tmp_path):
    _install(monkeypatch, _FinalOnlyLLM())

    async def approve(request):
        return austere.ApprovalDecision("approve")

    async with austere.Client(_config(tmp_path), on_approval=approve) as client:
        assert client.status().plan_mode is False
        async with client.stream("plan it", plan=True) as turn:
            assert (await anext(turn)).trigger == "plan"
            async for _event in turn:
                pass
        assert client.status().plan_mode is True


@pytest.mark.asyncio
async def test_resume_trigger(monkeypatch, tmp_path):
    _install(monkeypatch, ToolThenAnswer("read_file", {"file_path": "missing.txt"}))

    async with austere.Client(_config(tmp_path, max_steps=1)) as client:
        paused = await client.ask("read")
        assert paused.finish_reason == "step_limit"
        assert client.status().can_resume is True
        async with client.resume_stream() as turn:
            first = await anext(turn)
            async for _event in turn:
                pass

    assert first.trigger == "resume"


@pytest.mark.asyncio
async def test_awaiting_approval(monkeypatch, tmp_path):
    _install(monkeypatch, ToolThenAnswer("write_file", {"file_path": "new.txt", "content": "x"}))
    seen = []

    async def approve(request):
        seen.append(client.status())
        return austere.ApprovalDecision("approve")

    client = austere.Client(_config(tmp_path), on_approval=approve)
    async with client:
        await client.ask("write")
        after = client.status()

    assert (seen[0].state, seen[0].interaction, seen[0].interaction_tool_call_id) == (
        "awaiting_interaction",
        "approval",
        "call-1",
    )
    assert (after.state, after.interaction) == ("idle", None)


@pytest.mark.asyncio
async def test_awaiting_question(monkeypatch, tmp_path):
    question = {"questions": [{"text": "Which?", "choices": ["A", "B"]}]}
    _install(monkeypatch, ToolThenAnswer("ask_user_question", question))
    seen = []

    async def answer(request):
        seen.append(client.status())
        question = request.questions[0]
        return austere.QuestionResponse({question.id: austere.QuestionAnswer(selected=(question.choices[0].id,))})

    client = austere.Client(_config(tmp_path), on_question=answer)
    async with client:
        await client.ask("choose")

    assert (seen[0].state, seen[0].interaction, seen[0].interaction_tool_call_id) == (
        "awaiting_interaction",
        "question",
        "call-1",
    )


@pytest.mark.asyncio
async def test_pending_rollback_requires_recovery(monkeypatch, tmp_path):
    _install(monkeypatch, _FinalOnlyLLM())
    config = austere.ClientConfig(
        provider="deepseek", workspace=tmp_path, run_store_path=tmp_path / "runs", memory_enabled=False
    )
    async with austere.Client(config) as seed:
        _prepare_pending_rollback(seed._runtime)
        run_id = seed.run_id

    async with austere.Client(config) as client:
        await client.load_run(run_id)
        assert client.status().state == "recovery_required"
        await client.abandon_rollback()
        assert client.status().state == "idle"
