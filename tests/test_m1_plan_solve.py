from __future__ import annotations

import pytest

from austere.core.agents import build_plan_solve_graph
from austere.core.context.memory_store import MemoryStore
from austere.core.llm import StreamChunk
from austere.core.orchestration.engine import GraphEngine
from austere.core.runtime.run import Run
from austere.core.tools.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider


class PlanSolveLLM:
    def __init__(self):
        self.calls = []

    async def generate_stream(self, messages, tools=None):
        system = messages[0]["content"]
        self.calls.append((system, messages, tools))
        if "You are the Planner Agent" in system:
            assert tools is None
            assert messages[-1]["content"] == "make a test plan"
            yield StreamChunk(delta_type="text", text="<plan><goal>Test</goal><steps></steps></plan>")
        elif "You are the Executor Agent" in system:
            assert tools is not None
            if not any(message.get("role") == "tool" for message in messages):
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="call_1")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="echo")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"text": "ran"}')
            else:
                yield StreamChunk(
                    delta_type="text",
                    text=(
                        '<execution status="done"><step id="1" status="done" retries="0">'
                        '<result>ran</result></step></execution><done reason="all_steps_complete"/>'
                    ),
                )
        elif "You are the Summarizer Agent" in system:
            assert tools is None
            assert "ran" in messages[1]["content"]
            assert "old execution" not in messages[1]["content"]
            yield StreamChunk(delta_type="text", text="<summary><status>Completed</status></summary>")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


class ClarificationLLM:
    async def generate_stream(self, messages, tools=None):
        assert "You are the Planner Agent" in messages[0]["content"]
        assert tools is None
        yield StreamChunk(
            delta_type="text",
            text="<clarification><question>Which target?</question></clarification>",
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
async def test_plan_solve_graph_runs_plan_execute_tool_and_summarize():
    memory = MemoryStore()
    memory.append_message({"role": "user", "content": "old task"})
    memory.append_message({"role": "user", "content": "make a test plan"})
    memory.append_message(
        {"role": "assistant", "content": "old execution"},
        metadata={"node_id": "executor", "run_id": "old_run"},
    )
    run = Run(id="run_plan", memory=memory)
    graph = build_plan_solve_graph(PlanSolveLLM(), _executor())

    await GraphEngine(max_steps=10).run(graph, run)

    assert run.state.done is True
    assert [step.node_id for step in run.state.steps] == [
        "planner",
        "executor",
        "executor_tools",
        "executor",
        "summarizer",
    ]
    assert run.state.pending_tool_calls == []
    assert run.state.steps[-1].output.text == "<summary><status>Completed</status></summary>"


@pytest.mark.asyncio
async def test_plan_solve_graph_stops_on_clarification():
    memory = MemoryStore()
    memory.append_message({"role": "user", "content": "ambiguous task"})
    run = Run(id="run_clarify", memory=memory)
    graph = build_plan_solve_graph(ClarificationLLM(), _executor())

    await GraphEngine(max_steps=5).run(graph, run)

    assert run.state.done is True
    assert [step.node_id for step in run.state.steps] == ["planner"]
    assert "<clarification>" in run.state.steps[0].output.text
