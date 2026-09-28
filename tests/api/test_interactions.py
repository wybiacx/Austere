from __future__ import annotations

import asyncio
import json

import pytest

import austere
from austere.core.llm import LLMFactory, StreamChunk


class ToolThenAnswer:
    def __init__(self, name, arguments):
        self.name, self.arguments = name, arguments
        self.count = 0
        self.messages = []

    async def generate_stream(self, messages, tools=None):
        self.messages = messages
        self.count += 1
        if self.count == 1:
            yield StreamChunk(
                delta_type="tool_call",
                tool_index=0,
                tool_id="call-1",
                tool_name=self.name,
                tool_args=json.dumps(self.arguments),
            )
        else:
            yield StreamChunk(delta_type="text", text="alternative answer")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


def config(tmp_path, **kw):
    return austere.ClientConfig(provider="deepseek", workspace=tmp_path, run_store="memory", **kw)


def writer(monkeypatch):
    llm = ToolThenAnswer("write_file", {"file_path": "new.txt", "content": "hello"})
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: llm))
    return llm


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "action,reason", [("approve", "final_answer"), ("deny", "approval_denied"), ("cancel", "approval_canceled")]
)
async def test_approval_callback(monkeypatch, tmp_path, action, reason):
    writer(monkeypatch)
    requests = []

    async def approve(request):
        requests.append(request)
        return austere.ApprovalDecision(action)

    result = await austere.ask("write", config=config(tmp_path), on_approval=approve)
    assert result.finish_reason == reason
    assert requests[0].tool_name == "write_file"
    assert requests[0].preview is not None
    assert (tmp_path / "new.txt").exists() == (action == "approve")


@pytest.mark.asyncio
async def test_default_deny_continue_stays_denied(monkeypatch, tmp_path):
    llm = writer(monkeypatch)
    result = await austere.ask("write", config=config(tmp_path, on_denied="continue", max_steps=15))
    assert result.status == "completed"
    assert result.tool_calls[0].status == "denied"
    assert not (tmp_path / "new.txt").exists()
    assert llm.count == 2


@pytest.mark.asyncio
async def test_invalid_callback_fails_closed(monkeypatch, tmp_path):
    writer(monkeypatch)

    async def approve(request):
        return True

    with pytest.raises(austere.AustereExecutionError) as caught:
        await austere.ask("write", config=config(tmp_path), on_approval=approve)
    assert caught.value.code == "interaction_error"
    assert caught.value.partial_result is not None
    assert not (tmp_path / "new.txt").exists()


@pytest.mark.asyncio
async def test_cancel_pending_approval(monkeypatch, tmp_path):
    writer(monkeypatch)
    entered, exited = asyncio.Event(), asyncio.Event()

    async def approve(request):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            exited.set()

    async with austere.Client(config(tmp_path), on_approval=approve) as client:
        task = asyncio.create_task(client.ask("write"))
        await entered.wait()
        client.request_stop()
        assert (await task).finish_reason == "user_stop"
        assert exited.is_set()
        assert not (tmp_path / "new.txt").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("with_callback", [False, True])
async def test_question_callback_even_in_auto_mode(monkeypatch, tmp_path, with_callback):
    llm = ToolThenAnswer("ask_user_question", {"questions": [{"text": "Which?", "choices": ["A", "B"]}]})
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: llm))

    async def answer(request):
        q = request.questions[0]
        assert q.text == "Which?"
        return austere.QuestionResponse({q.id: austere.QuestionAnswer(selected=(q.choices[1].id,))})

    result = await austere.ask(
        "choose", config=config(tmp_path, approval="auto"), on_question=answer if with_callback else None
    )
    if with_callback:
        assert result.status == "completed"
        assert "B" in result.tool_calls[0].result_text
    else:
        assert result.finish_reason == "question_unanswered"
        assert llm.count == 1


@pytest.mark.asyncio
async def test_continue_requires_bound(monkeypatch, tmp_path):
    writer(monkeypatch)
    async with austere.Client(config(tmp_path, on_denied="continue", read_settings=False)) as client:
        with pytest.raises(austere.AustereConfigurationError, match="requires timeout or max_steps"):
            await client.ask("write")
