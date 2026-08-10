from __future__ import annotations

import pytest

from austere.core.context.history_metadata import node_metadata
from austere.core.context.history_store import HistoryStore
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.orchestration.context import (
    DispatchContextBuilder,
    NullContextBuilder,
    PolicyContextBuilder,
    all_node_text,
    latest_any_node_text,
    latest_node_text,
    latest_user_text,
    phase_history_messages,
    static_tools,
)
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.graph import ConditionalRoute, Edge, Graph
from austere.core.orchestration.node import NodeResult
from austere.core.orchestration.nodes import LLMNode, ToolNode
from austere.core.orchestration.spec import CompiledGraph
from austere.core.runtime.run import Run
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.llm_messages import llm_from_dict, llm_text


class WorkGraphLLM:
    def __init__(self):
        self.calls = []

    async def generate_stream(self, messages, tools=None):
        system = llm_text(messages[0])
        self.calls.append((system, messages, tools))
        if system == "PREPARE":
            assert tools is None
            assert llm_text(messages[-1]) == "make a test plan"
            yield StreamChunk(delta_type="text", text="<ready>prepared</ready>")
        elif system == "WORK":
            assert tools is not None
            if not any(message.role == "tool" for message in messages):
                assert llm_text(messages[1]) == "<ready>prepared</ready>"
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="call_1")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="echo")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"text": "ran"}')
            else:
                yield StreamChunk(delta_type="text", text="<done>ran</done>")
        elif system == "FINISH":
            assert tools is None
            assert "ran" in llm_text(messages[1])
            assert "old execution" not in llm_text(messages[1])
            yield StreamChunk(delta_type="text", text="<summary>complete</summary>")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


class ReviewGraphLLM:
    def __init__(self):
        self.review_inputs = []
        self.rewrite_inputs = []

    async def generate_stream(self, messages, tools=None):
        system = llm_text(messages[0])
        if system == "DRAFT":
            assert tools is not None
            assert llm_text(messages[1]) == "answer this carefully"
            if not any(message.role == "tool" for message in messages):
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="draft_call")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="echo")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"text": "fact"}')
            else:
                yield StreamChunk(delta_type="text", text="<done>draft with fact</done>")
        elif system == "REVIEW":
            assert tools is None
            self.review_inputs.append(llm_text(messages[1]))
            yield StreamChunk(delta_type="text", text="<review>Improve it</review>")
        elif system == "REWRITE":
            assert tools is not None
            self.rewrite_inputs.append(llm_text(messages[1]))
            if not any(message.role == "tool" for message in messages):
                call_id = f"rewrite_call_{len(self.rewrite_inputs)}"
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id=call_id)
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="echo")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"text": "verified"}')
            else:
                done_count = sum("rewrite" in item for item in self.review_inputs) + 1
                yield StreamChunk(delta_type="text", text=f"<done>rewrite {done_count}</done>")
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


def _done_outcome(text: str) -> str:
    return "done" if "<done" in text else ""


def _ready_outcome(text: str) -> str:
    return "ready" if "<ready" in text else ""


def _work_route(run: Run, _current: str, result: NodeResult) -> str:
    if run.state.pending_tool_calls:
        return "tools"
    if result.outcome == "done":
        return "finish"
    return "loop"


def _work_messages(store: HistoryStore, run_id: str | None):
    prepared = latest_node_text(store, "prepare", run_id)
    return [
        llm_from_dict({"role": "system", "content": "WORK"}),
        llm_from_dict({"role": "user", "content": prepared}),
        *phase_history_messages(
            store,
            message_node_id="work",
            tool_node_id="work_tools",
            run_id=run_id,
        ),
    ]


def _finish_messages(store: HistoryStore, run_id: str | None):
    return [
        llm_from_dict({"role": "system", "content": "FINISH"}),
        llm_from_dict({"role": "user", "content": all_node_text(store, "work", run_id)}),
    ]


def _build_work_graph(llm: WorkGraphLLM, tool_executor: ToolExecutor) -> CompiledGraph:
    graph = Graph(
        nodes={
            "prepare": LLMNode("prepare", SingleModelRouter(llm), outcome_extractor=_ready_outcome),
            "work": LLMNode("work", SingleModelRouter(llm), outcome_extractor=_done_outcome),
            "work_tools": ToolNode("work_tools", tool_executor),
            "finish": LLMNode("finish", SingleModelRouter(llm)),
        },
        entry="prepare",
        conditional_routes=[
            ConditionalRoute("prepare", lambda _run, _current, result: result.outcome, {"ready": "work"}),
            ConditionalRoute(
                "work",
                _work_route,
                {"tools": "work_tools", "finish": "finish", "loop": "work"},
            ),
        ],
        edges=[Edge("work_tools", "work")],
    )
    context_builder = DispatchContextBuilder(
        {
            "prepare": PolicyContextBuilder(
                build_messages=lambda store, _run_id: [
                    llm_from_dict({"role": "system", "content": "PREPARE"}),
                    llm_from_dict({"role": "user", "content": latest_user_text(store)}),
                ]
            ),
            "work": PolicyContextBuilder(
                build_messages=_work_messages,
                build_tools=static_tools(tool_executor.llm_tools()),
            ),
            "work_tools": NullContextBuilder(),
            "finish": PolicyContextBuilder(build_messages=_finish_messages),
        }
    )
    return CompiledGraph(graph=graph, context_builder=context_builder)


def _draft_route(run: Run, _current: str, result: NodeResult) -> str:
    if run.state.pending_tool_calls:
        return "tools"
    if result.outcome == "done":
        return "review"
    return "loop"


def _rewrite_rounds(run: Run) -> int:
    return sum(1 for step in run.state.steps if step.node_id == "rewrite" and step.output.outcome == "done")


def _rewrite_route(run: Run, _current: str, result: NodeResult) -> str:
    if run.state.pending_tool_calls:
        return "tools"
    if result.outcome != "done":
        return "loop"
    if _rewrite_rounds(run) < int(run.state.data.get("rewrite_rounds", 0)):
        return "review"
    return "end"


def _current_answer(store: HistoryStore, run_id: str | None) -> str:
    return latest_any_node_text(store, ["draft", "rewrite"], run_id)


def _rewrite_messages(store: HistoryStore, run_id: str | None):
    answer = _current_answer(store, run_id)
    review = latest_node_text(store, "review", run_id)
    return [
        llm_from_dict({"role": "system", "content": "REWRITE"}),
        llm_from_dict({"role": "user", "content": f"{answer}\n\n{review}"}),
        *phase_history_messages(
            store,
            message_node_id="rewrite",
            tool_node_id="rewrite_tools",
            after_latest_node_id="review",
            run_id=run_id,
        ),
    ]


def _build_review_graph(
    llm: ReviewGraphLLM,
    tool_executor: ToolExecutor,
    *,
    rewrite_rounds: int,
) -> CompiledGraph:
    graph = Graph(
        nodes={
            "draft": LLMNode("draft", SingleModelRouter(llm), outcome_extractor=_done_outcome),
            "draft_tools": ToolNode("draft_tools", tool_executor),
            "review": LLMNode("review", SingleModelRouter(llm)),
            "rewrite": LLMNode("rewrite", SingleModelRouter(llm), outcome_extractor=_done_outcome),
            "rewrite_tools": ToolNode("rewrite_tools", tool_executor),
        },
        entry="draft",
        conditional_routes=[
            ConditionalRoute(
                "draft",
                _draft_route,
                {"tools": "draft_tools", "review": "review", "loop": "draft"},
            ),
            ConditionalRoute(
                "rewrite",
                _rewrite_route,
                {"tools": "rewrite_tools", "review": "review", "end": None, "loop": "rewrite"},
            ),
        ],
        edges=[
            Edge("draft_tools", "draft"),
            Edge("review", "rewrite"),
            Edge("rewrite_tools", "rewrite"),
        ],
    )
    context_builder = DispatchContextBuilder(
        {
            "draft": PolicyContextBuilder(
                build_messages=lambda store, run_id: [
                    llm_from_dict({"role": "system", "content": "DRAFT"}),
                    llm_from_dict({"role": "user", "content": latest_user_text(store)}),
                    *phase_history_messages(
                        store,
                        message_node_id="draft",
                        tool_node_id="draft_tools",
                        run_id=run_id,
                    ),
                ],
                build_tools=static_tools(tool_executor.llm_tools()),
            ),
            "draft_tools": NullContextBuilder(),
            "review": PolicyContextBuilder(
                build_messages=lambda store, run_id: [
                    llm_from_dict({"role": "system", "content": "REVIEW"}),
                    llm_from_dict({"role": "user", "content": _current_answer(store, run_id)}),
                ]
            ),
            "rewrite": PolicyContextBuilder(
                build_messages=_rewrite_messages,
                build_tools=static_tools(tool_executor.llm_tools()),
            ),
            "rewrite_tools": NullContextBuilder(),
        }
    )
    return CompiledGraph(
        graph=graph,
        context_builder=context_builder,
        initial_state={"rewrite_rounds": rewrite_rounds},
    )


@pytest.mark.asyncio
async def test_policy_context_graph_runs_tool_loop_and_filters_history_by_run_id():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "old task"}))
    history.append_message(llm_from_dict({"role": "user", "content": "make a test plan"}))
    history.append_message(
        llm_from_dict({"role": "assistant", "content": "old execution"}),
        metadata=node_metadata("old_run", "work"),
    )
    run = Run(id="run_work", history=history)

    await GraphEngine(max_auto_steps=10).run(_build_work_graph(WorkGraphLLM(), _executor()), run)

    assert run.state.done is True
    assert [step.node_id for step in run.state.steps] == [
        "prepare",
        "work",
        "work_tools",
        "work",
        "finish",
    ]
    assert run.state.pending_tool_calls == []
    assert run.state.steps[-1].output.text == "<summary>complete</summary>"


@pytest.mark.asyncio
async def test_conditional_routes_can_reenter_tool_phase_for_multiple_rounds():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "old question"}))
    history.append_message(llm_from_dict({"role": "user", "content": "answer this carefully"}))
    run = Run(id="run_review", history=history)
    llm = ReviewGraphLLM()

    await GraphEngine(max_auto_steps=20).run(_build_review_graph(llm, _executor(), rewrite_rounds=2), run)

    assert run.state.done is True
    assert run.state.data["rewrite_rounds"] == 2
    assert [step.node_id for step in run.state.steps] == [
        "draft",
        "draft_tools",
        "draft",
        "review",
        "rewrite",
        "rewrite_tools",
        "rewrite",
        "review",
        "rewrite",
        "rewrite_tools",
        "rewrite",
    ]
    assert "draft with fact" in llm.review_inputs[0]
    assert "rewrite 1" in llm.review_inputs[1]
    assert run.state.steps[-1].output.text == "<done>rewrite 2</done>"
