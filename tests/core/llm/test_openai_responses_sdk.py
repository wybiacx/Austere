from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import BaseModel, Field

from austere.core.llm.messages import LLMMessage, LLMToolResult, TextBlock
from austere.core.llm.openai_responses import OpenAIResponsesLLM


class _AliasedCall(BaseModel):
    type: str = "function_call"
    call_id: str = "call_1"
    name: str = "echo"
    arguments: str = '{"text":"hi"}'
    async_: bool | None = Field(alias="async", default=None)


class _Response(BaseModel):
    output: list[_AliasedCall]

    def model_dump(self, *, by_alias=False, **kwargs):
        assert by_alias is True
        return super().model_dump(by_alias=by_alias, **kwargs)


class _Event(BaseModel):
    type: str = "response.output_item.done"
    output_index: int = 0
    item: _AliasedCall

    def model_dump(self, *, by_alias=False, **kwargs):
        assert by_alias is True
        return super().model_dump(by_alias=by_alias, **kwargs)


async def _stream(event):
    yield event
    yield {"type": "response.completed", "response": {"status": "completed"}}


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["nonstream", "stream_model", "stream_dict"])
@pytest.mark.parametrize("async_value", [True, False, None])
async def test_responses_sdk_uses_wire_aliases_through_next_request(monkeypatch, mode, async_value):
    call = _AliasedCall.model_validate({"async": async_value})
    wire_item = call.model_dump(by_alias=True)
    if mode == "nonstream":
        create = AsyncMock(side_effect=[_Response(output=[call]), _Response(output=[])])
    else:
        event = _Event(item=call)
        if mode == "stream_dict":
            event = event.model_dump(by_alias=True)
        create = AsyncMock(side_effect=[_stream(event), _Response(output=[])])
    client = SimpleNamespace(responses=SimpleNamespace(create=create))
    monkeypatch.setattr("austere.core.llm.openai_responses.openai.AsyncOpenAI", lambda **kwargs: client)
    llm = OpenAIResponsesLLM("model", "not-needed")
    messages = [LLMMessage(role="user", content=[TextBlock("echo hi")])]

    if mode == "nonstream":
        message = (await llm.generate(messages)).message
    else:
        chunks = [chunk async for chunk in llm.generate_stream(messages)]
        message = chunks[-1].message
    assert message is not None
    assert message.metadata["responses_output_items"] == [wire_item]
    original = deepcopy(message.metadata)
    result = LLMMessage(role="tool", tool_result=LLMToolResult(tool_call_id="call_1", content=[TextBlock("hi")]))

    await llm.generate([*messages, message, result])

    input_items = create.call_args.kwargs["input"]
    expected_call = {key: value for key, value in wire_item.items() if key != "async" or value is not None}
    assert input_items[1:] == [
        expected_call,
        {"type": "function_call_output", "call_id": "call_1", "output": "hi"},
    ]
    assert message.metadata == original
