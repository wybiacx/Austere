"""The execution context carries the model's tool_call id to the provider."""

from __future__ import annotations

import pytest

from austere.core.tools.flow import get_tool_execution_context
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.tool_execution import _run_single_tool_node


@pytest.mark.asyncio
async def test_provider_sees_run_step_and_tool_call_ids():
    seen: dict[str, str] = {}

    def ctx_tool(command: str) -> str:
        context = get_tool_execution_context()
        assert context is not None
        seen.update(run_id=context.run_id, step_id=context.step_id, tool_call_id=context.tool_call_id)
        return command

    provider = LocalToolProvider()
    provider.register(
        "ctx",
        "Report the execution context.",
        {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
        ctx_tool,
    )
    result = await _run_single_tool_node(ToolExecutor(provider), tool_name="ctx")

    assert result.tool_observations[0].result.text == "hello"
    assert seen == {"run_id": "run-journal", "step_id": "step-tools", "tool_call_id": "call_1"}
