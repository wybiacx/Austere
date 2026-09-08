from __future__ import annotations

import argparse
import asyncio
from copy import deepcopy
from importlib.machinery import EXTENSION_SUFFIXES
from importlib.metadata import version
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from openai.types.responses import Response, ResponseFunctionToolCall, ResponseOutputItemDoneEvent

import austere.core.llm.openai_responses as adapter
from austere.core.llm.messages import LLMMessage, LLMToolResult, TextBlock

CALL = {
    "type": "function_call",
    "id": "fc_offline",
    "call_id": "call_offline",
    "name": "echo",
    "arguments": '{"text":"offline"}',
    "status": "completed",
}


async def _events(item, *, raw: bool):
    event = ResponseOutputItemDoneEvent.model_construct(
        type="response.output_item.done", output_index=0, sequence_number=0, item=item
    )
    yield event.model_dump(by_alias=True) if raw else event
    yield {"type": "response.completed", "response": {"status": "completed"}}


def _llm(create):
    client = SimpleNamespace(responses=SimpleNamespace(create=create))
    # Patch before construction: this check never creates a real network client.
    with patch.object(adapter.openai, "AsyncOpenAI", return_value=client):
        return adapter.OpenAIResponsesLLM("offline-model", "not-needed")


async def _check_continuation(llm, create, message, expected_async):
    original = deepcopy(message.metadata)
    result = LLMMessage(
        role="tool",
        tool_result=LLMToolResult(tool_call_id="call_offline", content=[TextBlock("offline")]),
    )
    await llm.generate([message, result])
    input_items = create.call_args.kwargs["input"]
    assert len(input_items) == 2
    call, output = input_items
    assert call["type"] == "function_call"
    assert call["call_id"] == "call_offline"
    assert call["name"] == "echo"
    assert call["arguments"] == CALL["arguments"]
    assert "async_" not in call
    assert "id" not in call and "status" not in call
    if expected_async is None:
        assert "async" not in call
    else:
        assert call["async"] is expected_async
    assert output == {"type": "function_call_output", "call_id": "call_offline", "output": "offline"}
    assert message.metadata == original


async def _check_sdk(mode, async_fields):
    item = ResponseFunctionToolCall.model_validate({**CALL, **async_fields})
    response = Response.model_construct(output=[item], status="completed")
    empty_response = Response.model_construct(output=[], status="completed")
    first = response if mode == "nonstream" else _events(item, raw=mode == "stream_dict")
    create = AsyncMock(side_effect=[first, empty_response])
    llm = _llm(create)
    messages = [LLMMessage(role="user", content=[TextBlock("echo offline")])]
    if mode == "nonstream":
        message = (await llm.generate(messages)).message
    else:
        chunks = [chunk async for chunk in llm.generate_stream(messages)]
        message = chunks[-1].message
    assert message is not None
    assert message.metadata[adapter.RESPONSES_OUTPUT_ITEMS_METADATA_KEY] == [item.model_dump(by_alias=True)]
    await _check_continuation(llm, create, message, async_fields.get("async"))


async def _check_history(fields, expected_async):
    message = LLMMessage(role="assistant", metadata={adapter.RESPONSES_OUTPUT_ITEMS_METADATA_KEY: [{**CALL, **fields}]})
    create = AsyncMock(return_value=Response.model_construct(output=[], status="completed"))
    await _check_continuation(_llm(create), create, message, expected_async)


async def _run_checks():
    sdk_count = 0
    for mode in ("nonstream", "stream_model", "stream_dict"):
        for fields in ({}, {"async": True}, {"async": False}, {"async": None}):
            await _check_sdk(mode, fields)
            sdk_count += 1
    histories = [
        ({}, None),
        ({"async_": True}, True),
        ({"async_": False}, False),
        ({"async_": None}, None),
        ({"async": False, "async_": True}, False),
        ({"async": True, "async_": False}, True),
        ({"async": None, "async_": True}, None),
    ]
    for fields, expected in histories:
        await _check_history(fields, expected)
    print(f"通过：{sdk_count} 个 SDK 回合，{len(histories)} 个历史兼容场景；未调用网络。")


def main() -> int:
    parser = argparse.ArgumentParser(description="离线验证 Responses SDK 序列化和工具结果回传。")
    parser.add_argument("--require-compiled", action="store_true", help="要求加载安装后的编译扩展，而不是源码。")
    args = parser.parse_args()
    module_path = str(adapter.__file__)
    print(f"openai={version('openai')}，pydantic={version('pydantic')}")
    print(f"适配模块：{module_path}")
    if args.require_compiled and not module_path.endswith(tuple(EXTENSION_SUFFIXES)):
        parser.error("当前导入的适配模块不是编译扩展。")
    asyncio.run(_run_checks())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
