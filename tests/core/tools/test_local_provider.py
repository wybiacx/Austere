from __future__ import annotations

import pytest

from austere.core.llm.messages import (
    LLMToolSchema,
)
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.local_tool_provider import _provider


def test_local_provider_exposes_tool_definitions_and_llm_tools():
    provider = _provider()

    [definition] = provider.list()
    assert definition.name == "echo"
    assert definition.description == "Echo text."
    assert definition.schema == {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    }

    assert ToolExecutor(provider).llm_tools() == [
        LLMToolSchema(
            name="echo",
            description="Echo text.",
            input_schema=definition.schema,
        )
    ]


@pytest.mark.asyncio
async def test_local_provider_offloads_sync_tools_to_thread():
    import threading

    main = threading.main_thread()
    provider = LocalToolProvider()
    provider.register(
        "sync_thread",
        "Report the executing thread for a sync tool.",
        {"type": "object", "properties": {}},
        lambda: threading.current_thread() is main,
    )

    async def _async_thread():
        return threading.current_thread() is main

    provider.register(
        "async_thread",
        "Report the executing thread for an async tool.",
        {"type": "object", "properties": {}},
        _async_thread,
    )

    sync_result = await provider.invoke("sync_thread", {})
    async_result = await provider.invoke("async_thread", {})

    # Sync tools (bash/shell block for the whole command timeout) are offloaded
    # via asyncio.to_thread so the event loop stays free for the user stop
    # signal; async tools keep running on the loop.
    assert sync_result.data is False
    assert async_result.data is True
