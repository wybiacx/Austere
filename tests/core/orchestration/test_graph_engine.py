from __future__ import annotations

import pytest

from austere.core.context.history_store import HistoryStore
from austere.core.orchestration.context import DispatchContextBuilder, NullContextBuilder
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.graph import ConditionalRoute, Edge, Graph
from austere.core.orchestration.node import NodeContext, NodeResult
from austere.core.runtime.event import EventKind
from austere.core.runtime.run import Run
from tests.helpers.llm_messages import llm_from_dict, llm_text


class TextNode:
    def __init__(self, id: str, text: str):
        self.id = id
        self.text = text

    async def run(self, ctx: NodeContext) -> NodeResult:
        return NodeResult(
            llm_messages=[llm_from_dict({"role": "assistant", "content": self.text})],
            output_text=self.text,
        )


class PauseThenContinueNode:
    def __init__(self, id: str):
        self.id = id

    async def run(self, ctx: NodeContext) -> NodeResult:
        if ctx.state.data.get("resume_pause"):
            ctx.state.data.pop("resume_pause")
            return NodeResult(output_text="continue")
        return NodeResult(pause=True, output_text="pause")


@pytest.mark.asyncio
async def test_conditional_edges_see_latest_step_and_memory_before_routing():
    run = Run(id="run_edges", history=HistoryStore())
    seen = {}

    def route(current_run: Run, current: str, _result) -> str:
        seen["current"] = current
        seen["step_text"] = current_run.state.steps[-1].output.text
        seen["history_text"] = llm_text(list(current_run.history.items())[-1].content)
        return "chosen"

    graph = Graph(
        nodes={
            "start": TextNode("start", "go"),
            "chosen": TextNode("chosen", "done"),
            "fallback": TextNode("fallback", "wrong"),
        },
        entry="start",
        conditional_routes=[ConditionalRoute("start", route, {"chosen": "chosen"}, name="test_route")],
        edges=[
            Edge("start", "fallback"),
        ],
    )

    await GraphEngine(max_auto_steps=3).run(graph, run)

    assert seen == {"current": "start", "step_text": "go", "history_text": "go"}
    assert [step.node_id for step in run.state.steps] == ["start", "chosen"]


@pytest.mark.asyncio
async def test_graph_engine_default_has_no_step_cap():
    run = Run(id="run_uncapped_default", history=HistoryStore())
    nodes = {f"n{i}": TextNode(f"n{i}", str(i)) for i in range(105)}
    graph = Graph(
        nodes=nodes,
        entry="n0",
        edges=[Edge(f"n{i}", f"n{i + 1}") for i in range(104)],
    )

    await GraphEngine().run(graph, run)

    assert run.state.done is True
    assert run.state.current_node is None
    assert len(run.state.steps) == 105


@pytest.mark.asyncio
async def test_graph_stops_when_no_edge_matches():
    run = Run(id="run_no_edge", history=HistoryStore())
    graph = Graph(
        nodes={"start": TextNode("start", "stop")},
        entry="start",
        conditional_routes=[ConditionalRoute("start", lambda _run, _current, _result: None, {"missing": "missing"})],
    )

    await GraphEngine(max_auto_steps=2).run(graph, run)

    assert run.state.done is True
    assert run.state.current_node is None
    assert [step.node_id for step in run.state.steps] == ["start"]


@pytest.mark.asyncio
async def test_conditional_route_can_end_without_taking_direct_fallback():
    run = Run(id="run_route_end", history=HistoryStore())
    graph = Graph(
        nodes={
            "start": TextNode("start", "stop"),
            "fallback": TextNode("fallback", "wrong"),
        },
        entry="start",
        conditional_routes=[ConditionalRoute("start", lambda _run, _current, _result: "end", {"end": None})],
        edges=[Edge("start", "fallback")],
    )

    await GraphEngine(max_auto_steps=2).run(graph, run)

    assert run.state.done is True
    assert [step.node_id for step in run.state.steps] == ["start"]


@pytest.mark.asyncio
async def test_graph_pauses_without_following_default_edge():
    run = Run(id="run_pause", history=HistoryStore())
    graph = Graph(
        nodes={
            "pause": PauseThenContinueNode("pause"),
            "next": TextNode("next", "done"),
        },
        entry="pause",
        edges=[Edge("pause", "next")],
    )
    events = []

    await GraphEngine(max_auto_steps=2).run(graph, run, on_event=events.append)

    assert run.state.done is False
    assert run.state.current_node == "pause"
    assert [step.node_id for step in run.state.steps] == ["pause"]
    assert EventKind.RUN_PAUSED in {event.kind for event in events}
    assert EventKind.RUN_COMPLETED not in {event.kind for event in events}

    run.state.data["resume_pause"] = True
    await GraphEngine(max_auto_steps=3).run(graph, run, on_event=events.append)

    assert run.state.done is True
    assert run.state.current_node is None
    assert [step.node_id for step in run.state.steps] == ["pause", "pause", "next"]


@pytest.mark.asyncio
async def test_dispatch_context_builder_raises_for_unregistered_node():
    dispatcher = DispatchContextBuilder({"known": NullContextBuilder()})

    with pytest.raises(KeyError, match="no context builder registered"):
        await dispatcher.build(HistoryStore(), node_id="missing", run_id="r1")


@pytest.mark.asyncio
async def test_dispatch_context_builder_falls_back_to_default_when_provided():
    fallback = NullContextBuilder()
    dispatcher = DispatchContextBuilder({}, default=fallback)

    window = await dispatcher.build(HistoryStore(), node_id="anything", run_id="r1")

    assert window.llm_messages == []


@pytest.mark.asyncio
async def test_null_context_builder_returns_empty_window():
    builder = NullContextBuilder()

    window = await builder.build(HistoryStore(), node_id="tools", run_id="r1")

    assert window.llm_messages == []
    assert window.llm_tools is None


@pytest.mark.asyncio
async def test_completed_observer_sees_recorded_step_and_its_completion_event():
    run = Run(id="completed", history=HistoryStore())
    graph = Graph(nodes={"start": TextNode("start", "go")}, entry="start", edges=[])
    seen = []

    def on_event(event):
        if event.kind is EventKind.NODE_COMPLETED:
            assert run.state.steps[-1].id == event.step_id
            assert event in run.state.steps[-1].events
            seen.append(event)

    await GraphEngine().run(graph, run, on_event=on_event)
    assert len(seen) == 1
    assert run.state.steps[-1].events.count(seen[0]) == 1


@pytest.mark.asyncio
async def test_post_summary_estimation_failure_preserves_committed_result(caplog):
    class SummaryNode:
        id = "compact"

        async def run(self, ctx):
            return NodeResult(summary="summary", output_text="summary")

    run = Run(id="estimate-failure", history=HistoryStore())
    graph = Graph(nodes={"compact": SummaryNode()}, entry="compact", edges=[])
    calls = []

    def estimate():
        assert run.history.latest_summary().content == "summary"
        calls.append(True)
        raise ValueError("cannot estimate")

    await GraphEngine(summary_context_provider=estimate).run(graph, run)

    assert calls == [True]
    assert run.state.done is True
    assert run.state.current_node is None
    assert run.state.steps[-1].output.error is None
    assert run.state.steps[-1].output.post_summary_context is None
    assert "post-summary context estimation failed" in caplog.text
    assert any(event.kind is EventKind.NODE_COMPLETED for event in run.state.steps[-1].events)


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_failed_or_cancelled_summary_never_estimates_context(cancel):
    import asyncio

    error = asyncio.CancelledError if cancel else ValueError

    class SummaryNode:
        id = "compact"

        async def run(self, ctx):
            from austere.core.runtime.step import Usage

            exc = error("stopped")
            exc.usage = Usage(total_tokens=1)
            raise exc

    def estimate():
        pytest.fail("failed summary must not refresh context")

    run = Run(id="summary-failure", history=HistoryStore())
    graph = Graph(nodes={"compact": SummaryNode()}, entry="compact", edges=[])
    with pytest.raises(error):
        await GraphEngine(summary_context_provider=estimate).run(graph, run)
    assert run.history.latest_summary() is None
    assert run.state.current_node == "compact"
    assert run.state.steps[-1].output.post_summary_context is None


@pytest.mark.asyncio
async def test_node_completed_event_carries_timing_payload():
    run = Run(id="run_timing", history=HistoryStore())
    graph = Graph(nodes={"start": TextNode("start", "go")}, entry="start", edges=[])

    await GraphEngine(max_auto_steps=2).run(graph, run)

    completed = [event for event in run.events if event.kind == EventKind.NODE_COMPLETED]
    assert completed
    for event in completed:
        assert isinstance(event.payload["duration_ms"], int)
        assert event.payload["duration_ms"] >= 0
        assert isinstance(event.payload["context_build_ms"], int)
        assert event.payload["context_build_ms"] >= 0


@pytest.mark.asyncio
async def test_node_failed_event_carries_timing_payload():
    class BoomNode:
        id = "boom"

        async def run(self, ctx: NodeContext) -> NodeResult:
            raise RuntimeError("boom")

    run = Run(id="run_timing_failure", history=HistoryStore())
    graph = Graph(nodes={"boom": BoomNode()}, entry="boom", edges=[])

    with pytest.raises(RuntimeError, match="boom"):
        await GraphEngine(max_auto_steps=2).run(graph, run)

    failed = [event for event in run.events if event.kind == EventKind.NODE_FAILED]
    assert len(failed) == 1
    assert failed[0].payload["duration_ms"] >= 0
    assert failed[0].payload["context_build_ms"] >= 0


class FailingNode:
    id = "fail"

    async def run(self, ctx: NodeContext):
        raise RuntimeError("boom")


@pytest.mark.asyncio
async def test_graph_engine_records_failed_node_step_and_event():
    run = Run(id="run_fail", history=HistoryStore())
    graph = Graph(nodes={"fail": FailingNode()}, entry="fail")
    events = []

    with pytest.raises(RuntimeError, match="boom"):
        await GraphEngine(max_auto_steps=1).run(graph, run, on_event=events.append)

    assert run.state.done is False
    assert run.state.current_node == "fail"
    assert len(run.state.steps) == 1
    failed_step = run.state.steps[0]
    assert failed_step.node_id == "fail"
    assert failed_step.output.error == "RuntimeError: boom"
    assert EventKind.NODE_FAILED in {event.kind for event in failed_step.events}
    assert EventKind.NODE_FAILED in {event.kind for event in events}
