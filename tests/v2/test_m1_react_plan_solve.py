from __future__ import annotations

import pytest

from core.llm.base import StreamChunk
from core_v2.agents import build_react_plan_solve_graph
from core_v2.context.memory_store import MemoryStore
from core_v2.orchestration.engine import GraphEngine
from core_v2.runtime.run import Run
from core_v2.tools.executor import ToolExecutor
from core_v2.tools.providers.local import LocalToolProvider


class HybridLLM:
    def __init__(self, decision: str = "plan"):
        self.decision = decision
        self.react_messages = []
        self.react_tools = []

    async def generate_stream(self, messages, tools=None):
        system_text = "\n".join(message["content"] for message in messages if message.get("role") == "system")
        if "decide whether a ReAct agent needs an auxiliary plan" in system_text:
            assert tools is None
            yield StreamChunk(delta_type="text", text=f"<decision>{self.decision}</decision><reason>test</reason>")
        elif "auxiliary Planner for a ReAct agent" in system_text:
            assert tools is None
            assert messages[-1]["content"] == "use the helper"
            yield StreamChunk(delta_type="text", text="<plan><goal>Use echo</goal><steps></steps></plan>")
        else:
            self.react_messages.append(messages)
            self.react_tools.append(tools)
            if self.decision == "plan":
                assert "Auxiliary plan for the current turn" in system_text
            else:
                assert "Auxiliary plan for the current turn" not in system_text
            assert not any(
                message.get("role") == "assistant" and "<plan>" in str(message.get("content"))
                for message in messages
            )
            if not any(message.get("role") == "tool" for message in messages):
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="call_1")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="echo")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"text": "ok"}')
            else:
                yield StreamChunk(delta_type="text", text="final ok")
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
async def test_react_plan_solve_uses_auxiliary_plan_then_react_tool_loop():
    memory = MemoryStore()
    memory.append_message({"role": "system", "content": "Base ReAct behavior"})
    memory.append_message({"role": "user", "content": "use the helper"})
    run = Run(id="run_hybrid", memory=memory)
    llm = HybridLLM()
    executor = _executor()
    graph = build_react_plan_solve_graph(llm, executor)

    await GraphEngine(max_steps=6).run(graph, run)

    assert run.state.done is True
    assert run.state.pending_tool_calls == []
    assert [step.node_id for step in run.state.steps] == [
        "plan_decider",
        "planner",
        "react",
        "react_tools",
        "react",
    ]
    assert llm.react_tools[0] == executor.schemas()
    assert run.state.steps[-1].output.text == "final ok"


@pytest.mark.asyncio
async def test_react_plan_solve_skips_plan_when_decider_chooses_direct():
    memory = MemoryStore()
    memory.append_message({"role": "system", "content": "Base ReAct behavior"})
    memory.append_message({"role": "user", "content": "simple question"})
    memory.append_message(
        {"role": "assistant", "content": "<plan><goal>stale</goal></plan>"},
        metadata={"node_id": "planner", "run_id": "old_run"},
    )
    run = Run(id="run_hybrid_direct", memory=memory)
    llm = HybridLLM(decision="direct")
    executor = _executor()
    graph = build_react_plan_solve_graph(llm, executor)

    await GraphEngine(max_steps=5).run(graph, run)

    assert run.state.done is True
    assert [step.node_id for step in run.state.steps] == ["plan_decider", "react", "react_tools", "react"]
    assert llm.react_tools[0] == executor.schemas()
    assert run.state.steps[-1].output.text == "final ok"
