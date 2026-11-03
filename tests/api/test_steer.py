from __future__ import annotations

import asyncio

import pytest

import austere
from austere.core.llm import LLMFactory, StreamChunk
from tests.helpers.llm_messages import llm_text
from tests.helpers.sdk_api import BlockingLLM, ToolThenAnswer


class _GatedLLM:
    """First call waits for the gate (then answers or fails); later calls answer at once."""

    def __init__(self, *, fail: bool = False):
        self.entered = asyncio.Event()
        self.gate = asyncio.Event()
        self.fail = fail
        self.calls: list[list] = []

    async def generate_stream(self, messages, tools=None):
        self.calls.append(list(messages))
        if len(self.calls) == 1:
            self.entered.set()
            await self.gate.wait()
            if self.fail:
                raise RuntimeError("provider exploded")
        yield StreamChunk(delta_type="text", text=f"answer {len(self.calls)}")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


def _config(tmp_path):
    return austere.ClientConfig(provider="deepseek", workspace=tmp_path, run_store="memory", read_settings=False)


def _install(monkeypatch, llm) -> None:
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))


@pytest.mark.asyncio
async def test_accepted_steer_continues_the_same_turn(monkeypatch, tmp_path):
    llm = _GatedLLM()
    _install(monkeypatch, llm)

    async with austere.Client(_config(tmp_path)) as client:
        async with client.stream("first") as turn:
            await llm.entered.wait()
            accepted = client.steer("also check the tests")
            llm.gate.set()
            events = [event async for event in turn]
            result = await turn.result()
        history = client.history()

    assert accepted.status == "accepted" and accepted.steer_id
    [steered] = [event for event in events if event.type == "user_steered"]
    assert (steered.steer_id, steered.text) == (accepted.steer_id, "also check the tests")
    assert [event.type for event in events].count("turn_started") == 1
    assert result.answer == "answer 2" and result.returned_steers == ()
    # The steer lands, then the (default-on) time-context reminder behind it.
    assert "also check the tests" in llm_text(llm.calls[1][-2])
    assert "Current local time:" in llm_text(llm.calls[1][-1])
    assert [(m.role, m.content) for m in history.messages] == [
        ("user", "first"),
        ("assistant", "answer 1"),
        ("user", "also check the tests"),
        ("assistant", "answer 2"),
    ]


@pytest.mark.asyncio
async def test_steer_right_after_the_turn_starts_is_accepted(monkeypatch, tmp_path):
    llm = _GatedLLM()
    _install(monkeypatch, llm)

    async with austere.Client(_config(tmp_path)) as client:
        async with client.stream("first") as turn:
            # No loop iteration yet: status already says running, so steer must land.
            assert client.status().state == "running"
            receipt = client.steer("early")
            llm.gate.set()
            result = await turn.result()

    assert receipt.status == "accepted"
    assert result.returned_steers == ()


@pytest.mark.asyncio
async def test_idle_and_invalid_steer(monkeypatch, tmp_path):
    _install(monkeypatch, _GatedLLM())
    client = austere.Client(_config(tmp_path))
    with pytest.raises(austere.AustereStateError):
        client.steer("too early")

    async with client:
        assert client.steer("nothing running") == austere.SteerResult("no_turn")
        with pytest.raises(austere.AustereConfigurationError):
            client.steer("   ")
        with pytest.raises(austere.AustereConfigurationError):
            client.steer(None)  # type: ignore[arg-type]

    with pytest.raises(austere.AustereStateError):
        client.steer("after close")


@pytest.mark.asyncio
async def test_stop_returns_unsent_steers_in_order(monkeypatch, tmp_path):
    llm = BlockingLLM()
    _install(monkeypatch, llm)

    async with austere.Client(_config(tmp_path)) as client:
        task = asyncio.create_task(client.ask("hello"))
        await llm.entered.wait()
        assert client.steer("first").status == "accepted"
        assert client.steer("second").status == "accepted"
        client.request_stop()
        result = await task
        assert client.steer("late") == austere.SteerResult("no_turn")

    assert result.finish_reason == "user_stop"
    assert result.returned_steers == ("first", "second")


@pytest.mark.asyncio
async def test_error_returns_unsent_steer_on_the_partial_result(monkeypatch, tmp_path):
    llm = _GatedLLM(fail=True)
    _install(monkeypatch, llm)

    async with austere.Client(_config(tmp_path)) as client:
        task = asyncio.create_task(client.ask("hello"))
        await llm.entered.wait()
        assert client.steer("keep me").status == "accepted"
        llm.gate.set()
        with pytest.raises(austere.AustereExecutionError) as caught:
            await task

    assert caught.value.partial_result.returned_steers == ("keep me",)


@pytest.mark.asyncio
async def test_steer_during_approval_lands_after_the_batch(monkeypatch, tmp_path):
    llm = ToolThenAnswer("write_file", {"file_path": "new.txt", "content": "x"})
    _install(monkeypatch, llm)
    receipts = []

    async def approve(request):
        receipts.append(client.steer("use tabs"))
        return austere.ApprovalDecision("approve")

    client = austere.Client(_config(tmp_path), on_approval=approve)
    async with client:
        result = await client.ask("write")

    assert receipts[0].status == "accepted"
    assert result.returned_steers == ()
    roles = [message.role for message in llm.messages]
    assert roles[-3:] == ["tool", "user", "user"] and "use tabs" in llm_text(llm.messages[-2])
    assert "Current local time:" in llm_text(llm.messages[-1])
