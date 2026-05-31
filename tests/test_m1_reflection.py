from __future__ import annotations

import pytest

from austere.core.agents import build_reflection_graph
from austere.core.context.memory_store import MemoryStore
from austere.core.llm import StreamChunk
from austere.core.orchestration.engine import GraphEngine
from austere.core.runtime.run import Run
from austere.core.tools.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider


class ReflectionLLM:
    def __init__(self):
        self.critic_inputs = []
        self.improver_inputs = []

    async def generate_stream(self, messages, tools=None):
        system = messages[0]["content"]
        if "Generator Agent" in system:
            assert tools is not None
            assert messages[1]["content"] == "answer this carefully"
            if not any(message.get("role") == "tool" for message in messages):
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="gen_call")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="echo")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"text": "fact"}')
            else:
                yield StreamChunk(
                    delta_type="text",
                    text="<answer><response>draft with fact</response></answer><done/>",
                )
        elif "Critic Agent" in system:
            assert tools is None
            self.critic_inputs.append(messages[1]["content"])
            yield StreamChunk(delta_type="text", text="<critique><overall>Improve it</overall></critique><done/>")
        elif "Improver Agent" in system:
            assert tools is not None
            self.improver_inputs.append(messages[1]["content"])
            if not any(message.get("role") == "tool" for message in messages):
                call_id = f"imp_call_{len(self.improver_inputs)}"
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id=call_id)
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="echo")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"text": "verified"}')
            else:
                done_count = sum("improved" in item for item in self.critic_inputs) + 1
                yield StreamChunk(
                    delta_type="text",
                    text=f"<answer><response>improved {done_count}</response></answer><done/>",
                )
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


def _executor() -> ToolExecutor:
    provider = LocalToolProvider()
    provider.register(
        "echo",
        "Echo text.",
        {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
        lambda text: text,
    )
    return ToolExecutor(provider)


@pytest.mark.asyncio
async def test_reflection_graph_runs_tool_loops_and_rounds():
    memory = MemoryStore()
    memory.append_message({"role": "user", "content": "old question"})
    memory.append_message({"role": "user", "content": "answer this carefully"})
    run = Run(id="run_reflect", memory=memory)
    llm = ReflectionLLM()
    graph = build_reflection_graph(llm, _executor(), reflection_rounds=2)

    await GraphEngine(max_steps=20).run(graph, run)

    assert run.state.done is True
    assert "reflection_round" not in run.state.data
    assert run.state.data["reflection_rounds"] == 2
    assert [step.node_id for step in run.state.steps] == [
        "generator",
        "generator_tools",
        "generator",
        "critic",
        "improver",
        "improver_tools",
        "improver",
        "critic",
        "improver",
        "improver_tools",
        "improver",
    ]
    assert "draft with fact" in llm.critic_inputs[0]
    assert "improved 1" in llm.critic_inputs[1]
    assert run.state.steps[-1].output.text == "<answer><response>improved 2</response></answer><done/>"
