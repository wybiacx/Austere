from __future__ import annotations

import pytest

from austere.core.context.history_store import HistoryStore
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.graph import Edge, Graph
from austere.core.orchestration.node import NodeContext, NodeResult
from austere.core.persistence import (
    restore_run,
    snapshot_run,
)
from austere.core.runtime.run import Run
from tests.helpers.llm_messages import llm_from_dict


class TextNode:
    def __init__(self, id: str, text: str):
        self.id = id
        self.text = text
        self.calls = 0

    async def run(self, ctx: NodeContext) -> NodeResult:
        self.calls += 1
        return NodeResult(
            llm_messages=[llm_from_dict({"role": "assistant", "content": self.text})],
            output_text=self.text,
        )


class FailOnceNode:
    id = "fail"

    async def run(self, ctx: NodeContext) -> NodeResult:
        if not ctx.state.data.get("failed_once"):
            ctx.state.data["failed_once"] = True
            raise RuntimeError("boom")
        return NodeResult(
            llm_messages=[llm_from_dict({"role": "assistant", "content": "recovered"})],
            output_text="recovered",
        )


@pytest.mark.asyncio
async def test_m5_graph_engine_checkpoint_restores_next_node_boundary():
    run = Run(id="run_resume", history=HistoryStore())
    start = TextNode("start", "start")
    middle = TextNode("middle", "middle")
    end = TextNode("end", "end")
    graph = Graph(
        nodes={"start": start, "middle": middle, "end": end},
        entry="start",
        edges=[Edge("start", "middle"), Edge("middle", "end")],
    )
    snapshots = []

    with pytest.raises(RuntimeError, match="max_auto_steps=1"):
        await GraphEngine(max_auto_steps=1).run(
            graph,
            run,
            checkpoint=lambda current_run: snapshots.append(snapshot_run(current_run)),
        )

    assert snapshots[-1].state["current_node"] == "middle"
    restored = restore_run(snapshots[-1])

    await GraphEngine(max_auto_steps=5).run(graph, restored)

    assert restored.state.done is True
    assert [step.node_id for step in restored.state.steps] == ["start", "middle", "end"]
    assert start.calls == 1
    assert middle.calls == 1
    assert end.calls == 1


@pytest.mark.asyncio
async def test_m5_graph_engine_completed_run_does_not_rerun():
    node = TextNode("only", "done")
    graph = Graph(nodes={"only": node}, entry="only")
    run = Run(id="run_done", history=HistoryStore())

    await GraphEngine(max_auto_steps=2).run(graph, run)
    restored = restore_run(snapshot_run(run))
    await GraphEngine(max_auto_steps=2).run(graph, restored)

    assert node.calls == 1
    assert [step.node_id for step in restored.state.steps] == ["only"]


@pytest.mark.asyncio
async def test_m5_failed_node_snapshot_retries_same_node():
    run = Run(id="run_failed", history=HistoryStore())
    graph = Graph(nodes={"fail": FailOnceNode()}, entry="fail")
    snapshots = []

    with pytest.raises(RuntimeError, match="boom"):
        await GraphEngine(max_auto_steps=2).run(
            graph,
            run,
            checkpoint=lambda current_run: snapshots.append(snapshot_run(current_run)),
        )

    assert snapshots[-1].state["current_node"] == "fail"
    assert snapshots[-1].state["done"] is False
    restored = restore_run(snapshots[-1])

    await GraphEngine(max_auto_steps=2).run(graph, restored)

    assert restored.state.done is True
    assert [step.node_id for step in restored.state.steps] == ["fail", "fail"]
    assert restored.state.steps[0].output.error == "RuntimeError: boom"
    assert restored.state.steps[-1].output.text == "recovered"
