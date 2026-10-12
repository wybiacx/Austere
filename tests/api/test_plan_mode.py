from __future__ import annotations

import asyncio
import json

import pytest

import austere
from austere.app.factory import HeadlessRuntimeConfig, build_headless_runtime
from austere.core.llm import LLMFactory, StreamChunk
from tests.helpers.llm_messages import llm_text
from tests.helpers.rollback import _prepare_pending_rollback

PLAN_V1 = "# Plan\n\n1. do the thing\n"
PLAN_V2 = "# Plan\n\n1. do the thing\n2. add retries\n"


def _call(call_id: str, name: str, arguments: dict) -> list[StreamChunk]:
    return [
        StreamChunk(
            delta_type="tool_call", tool_index=0, tool_id=call_id, tool_name=name, tool_args=json.dumps(arguments)
        ),
        StreamChunk(delta_type="done", usage={"total_tokens": 1}),
    ]


def _text(text: str) -> list[StreamChunk]:
    return [StreamChunk(delta_type="text", text=text), StreamChunk(delta_type="done", usage={"total_tokens": 1})]


class _ScriptedLLM:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.tool_names: list[set[str]] = []

    async def generate_stream(self, messages, tools=None):
        self.tool_names.append({tool.name for tool in tools or ()})
        for chunk in self.responses.pop(0):
            yield chunk


def _plan_llm(*, revise: bool = False) -> _ScriptedLLM:
    responses = [_call("w1", "write_plan", {"content": PLAN_V1}), _call("x1", "exit_plan_mode", {})]
    if revise:
        responses += [_call("w2", "write_plan", {"content": PLAN_V2}), _call("x2", "exit_plan_mode", {})]
    return _ScriptedLLM(*responses, _text("executing approved plan"))


class _Reviewer:
    def __init__(self, *decisions: austere.ApprovalDecision):
        self.decisions = list(decisions)
        self.requests: list[austere.ApprovalRequest] = []

    async def __call__(self, request: austere.ApprovalRequest) -> austere.ApprovalDecision:
        self.requests.append(request)
        return self.decisions.pop(0)


def _config(**overrides) -> austere.ClientConfig:
    return austere.ClientConfig(provider="deepseek", run_store="memory", read_settings=False, **overrides)


def _install(monkeypatch, llm) -> None:
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))


@pytest.mark.asyncio
async def test_plan_turn_is_reviewed_through_on_approval(monkeypatch):
    _install(monkeypatch, _plan_llm())
    reviewer = _Reviewer(austere.ApprovalDecision("approve"))

    async with austere.Client(_config(), on_approval=reviewer) as client:
        result = await client.ask("ship the feature", plan=True)

    assert result.status == "completed"
    assert result.answer == "executing approved plan"
    [request] = reviewer.requests
    assert request.tool_name == "exit_plan_mode"
    assert request.preview is not None and request.preview.content == PLAN_V1
    assert [call.name for call in result.tool_calls] == ["write_plan", "exit_plan_mode"]
    assert result.tool_calls[-1].status == "ok"


@pytest.mark.asyncio
async def test_deny_with_feedback_revises_in_the_same_turn(monkeypatch):
    _install(monkeypatch, _plan_llm(revise=True))
    reviewer = _Reviewer(
        austere.ApprovalDecision("deny", feedback="add retries"),
        austere.ApprovalDecision("approve"),
    )

    async with austere.Client(_config(), on_approval=reviewer) as client:
        async with client.stream("ship the feature", plan=True) as turn:
            async for _event in turn:
                pass
            result = await turn.result()

    assert result.status == "completed" and result.finish_reason == "final_answer"
    assert [r.preview.content for r in reviewer.requests] == [PLAN_V1, PLAN_V2]
    denied = result.tool_calls[1]
    assert denied.name == "exit_plan_mode" and denied.status == "denied"
    assert "add retries" in denied.result_text


@pytest.mark.asyncio
async def test_deny_without_feedback_follows_on_denied(monkeypatch):
    _install(monkeypatch, _plan_llm())
    reviewer = _Reviewer(austere.ApprovalDecision("deny"))

    async with austere.Client(_config(), on_approval=reviewer) as client:
        result = await client.ask("ship the feature", plan=True)

    assert (result.status, result.finish_reason) == ("stopped", "approval_denied")


@pytest.mark.asyncio
async def test_auto_approval_still_reviews_plans_by_default(monkeypatch):
    _install(monkeypatch, _plan_llm())
    reviewer = _Reviewer(austere.ApprovalDecision("approve"))

    async with austere.Client(_config(approval="auto"), on_approval=reviewer) as client:
        result = await client.ask("ship the feature", plan=True)

    assert result.status == "completed"
    assert [r.tool_name for r in reviewer.requests] == ["exit_plan_mode"]


@pytest.mark.asyncio
async def test_auto_approval_can_skip_plan_review(monkeypatch):
    _install(monkeypatch, _plan_llm())

    async with austere.Client(_config(approval="auto", review_plans_in_auto=False)) as client:
        result = await client.ask("ship the feature", plan=True)

    assert result.status == "completed"
    assert result.tool_calls[-1].name == "exit_plan_mode" and result.tool_calls[-1].status == "ok"


@pytest.mark.asyncio
async def test_auto_plan_registers_enter_plan_mode(monkeypatch):
    llm = _ScriptedLLM(_text("ok"), _text("ok"))
    _install(monkeypatch, llm)
    reviewer = _Reviewer()

    async with austere.Client(_config(), on_approval=reviewer) as client:
        await client.ask("hello")
    async with austere.Client(_config(auto_plan=True), on_approval=reviewer) as client:
        await client.ask("hello")

    assert "enter_plan_mode" not in llm.tool_names[0]
    assert "enter_plan_mode" in llm.tool_names[1]
    assert {"write_plan", "update_plan", "exit_plan_mode"} <= llm.tool_names[0]


def test_auto_plan_without_reviewer_is_rejected():
    with pytest.raises(austere.AustereConfigurationError, match="on_approval"):
        austere.Client(_config(auto_plan=True))
    with pytest.raises(austere.AustereConfigurationError, match="on_approval"):
        austere.Client(_config(auto_plan=True, approval="auto"))
    austere.Client(_config(auto_plan=True, approval="auto", review_plans_in_auto=False))


@pytest.mark.asyncio
async def test_plan_turn_without_reviewer_is_rejected(monkeypatch):
    _install(monkeypatch, _plan_llm())

    async with austere.Client(_config()) as client:
        with pytest.raises(austere.AustereConfigurationError, match="on_approval"):
            await client.ask("ship the feature", plan=True)
        with pytest.raises(austere.AustereConfigurationError, match="non-empty task"):
            await client.ask("  ", plan=True)
        assert client.history().messages == []


def test_headless_runtime_keeps_auto_plan_semantics_by_default():
    assert build_headless_runtime(HeadlessRuntimeConfig(provider="deepseek")).policy.review_plans_in_auto is False
    runtime = build_headless_runtime(austere.ClientConfig(provider="deepseek").to_runtime_config())
    assert runtime.policy.review_plans_in_auto is True
    assert runtime.plan_mode_tool is False


class _RecordingLLM:
    """Answers with text; the call numbered ``hold`` waits on ``gate``."""

    def __init__(self, hold: int | None = None):
        self.calls: list[str] = []
        self.entered = asyncio.Event()
        self.gate = asyncio.Event()
        self.hold = hold

    async def generate_stream(self, messages, tools=None):
        self.calls.append("\n".join(llm_text(message) for message in messages))
        if len(self.calls) == self.hold:
            self.entered.set()
            await self.gate.wait()
        for chunk in _text(f"answer {len(self.calls)}"):
            yield chunk


@pytest.mark.asyncio
async def test_host_exits_plan_mode_while_idle(monkeypatch):
    llm = _RecordingLLM()
    _install(monkeypatch, llm)

    async with austere.Client(_config(), on_approval=_Reviewer()) as client:
        await client.ask("draft a plan", plan=True)
        assert client.status().plan_mode is True
        assert await client.exit_plan_mode() is True
        assert client.status().plan_mode is False
        assert await client.exit_plan_mode() is False
        await client.ask("carry on")

    assert "Mode: planning" in llm.calls[0]
    assert "Mode: inactive" in llm.calls[1]


@pytest.mark.asyncio
async def test_exit_plan_mode_requires_an_idle_client(monkeypatch):
    llm = _RecordingLLM(hold=1)
    _install(monkeypatch, llm)

    async with austere.Client(_config(), on_approval=_Reviewer()) as client:
        turn = asyncio.create_task(client.ask("draft a plan", plan=True))
        await llm.entered.wait()
        with pytest.raises(austere.AustereStateError):
            await client.exit_plan_mode()
        llm.gate.set()
        await turn
        assert client.status().plan_mode is True


@pytest.mark.asyncio
async def test_exit_plan_mode_is_blocked_by_pending_rollback(monkeypatch, tmp_path):
    _install(monkeypatch, _RecordingLLM())
    config = austere.ClientConfig(
        provider="deepseek", read_settings=False, run_store_path=tmp_path / "runs", memory_enabled=False
    )
    async with austere.Client(config, on_approval=_Reviewer()) as seed:
        await seed.ask("draft a plan", plan=True)
        _prepare_pending_rollback(seed._runtime)
        run_id = seed.run_id

    async with austere.Client(config, on_approval=_Reviewer()) as client:
        await client.load_run(run_id)
        with pytest.raises(austere.AustereStateError, match="rollback"):
            await client.exit_plan_mode()
