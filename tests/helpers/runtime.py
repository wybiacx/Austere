from __future__ import annotations

from austere.app.runtime import AgentRuntimeV2
from austere.core.instructions import InstructionBundle
from austere.core.llm import StreamChunk
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider


class FinalOnlyLLM:
    async def generate_stream(self, messages, tools=None):
        yield StreamChunk(delta_type="text", text="ok")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 3})


def _make_runtime() -> AgentRuntimeV2:
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instructions=InstructionBundle(),
    )
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())
    return runtime
