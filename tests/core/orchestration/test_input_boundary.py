from __future__ import annotations

import pytest

from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.llm.messages import LLMMessage, TextBlock
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.graph import ConditionalRoute, Edge, Graph
from austere.core.orchestration.node import NodeContext, NodeResult
from austere.core.orchestration.nodes.human_node import HumanNode
from austere.core.runtime.event import EventKind
from austere.core.runtime.human import is_awaiting_human
from austere.core.runtime.run import Run


class _Pass:
    def __init__(self, id: str):
        self.id = id

    async def run(self, ctx: NodeContext) -> NodeResult:
        return NodeResult()


class _Answer:
    """Final answer per call; ``outputs`` scripts blank replies or stops."""

    def __init__(self, outputs: list[str], *, stop: bool = False):
        self.id = "llm"
        self.outputs = list(outputs)
        self.stop = stop
        self.calls = 0

    async def run(self, ctx: NodeContext) -> NodeResult:
        text = self.outputs[min(self.calls, len(self.outputs) - 1)]
        self.calls += 1
        message = LLMMessage(role="assistant", content=[TextBlock(text)] if text else [])
        return NodeResult(llm_messages=[message], output_text=text, stop=self.stop)


def _graph(llm: _Answer) -> Graph:
    def llm_route(_run, _current, result):
        return "gate" if not result.output_text else "human"

    return Graph(
        nodes={"gate": _Pass("gate"), "llm": llm, "human": HumanNode("human")},
        entry="gate",
        edges=[Edge("gate", "llm"), Edge("human", "gate")],
        conditional_routes=[ConditionalRoute("llm", llm_route)],
    )


@pytest.mark.asyncio
async def test_before_pause_true_continues_the_turn_without_pausing():
    run = Run(id="r", history=HistoryStore())
    llm = _Answer(["first", "second"])
    calls: list[str] = []

    def boundary(run: Run, kind: str) -> bool:
        calls.append(kind)
        if kind == "before_pause" and llm.calls == 1:
            run.history.append_message(LLMMessage(role="user", content=[TextBlock("steer")]))
            return True
        return False

    await GraphEngine(input_boundary=boundary).run(_graph(llm), run)

    assert llm.calls == 2
    assert calls == ["before_pause", "before_pause"]
    assert [event.kind for event in run.events].count(EventKind.RUN_PAUSED) == 1
    roles = [item.content.role for item in run.history.items(kind=HistoryItemKind.MESSAGE)]
    assert roles == ["assistant", "user", "assistant"]
    # The second answer paused normally: the turn is waiting for the user.
    assert run.state.current_node == "human"
    assert is_awaiting_human(run.state)


@pytest.mark.asyncio
async def test_before_model_runs_when_advancing_into_the_entry_node():
    run = Run(id="r", history=HistoryStore())
    llm = _Answer(["", "answer"])  # blank reply loops back through the entry node
    calls: list[str] = []

    await GraphEngine(input_boundary=lambda run, kind: calls.append(kind) or False).run(_graph(llm), run)

    assert calls == ["before_model", "before_pause"]


@pytest.mark.asyncio
async def test_closing_runs_before_completion_and_never_continues():
    run = Run(id="r", history=HistoryStore())
    calls: list[str] = []

    def boundary(run: Run, kind: str) -> bool:
        calls.append(kind)
        return True  # ignored: completion never continues

    await GraphEngine(input_boundary=boundary).run(_graph(_Answer(["done"], stop=True)), run)

    assert calls == ["closing"]
    assert run.state.done is True
    assert [event.kind for event in run.events][-1] == EventKind.RUN_COMPLETED


@pytest.mark.asyncio
async def test_no_boundary_keeps_the_existing_pause():
    run = Run(id="r", history=HistoryStore())

    await GraphEngine().run(_graph(_Answer(["answer"])), run)

    assert run.state.current_node == "human"
    assert [event.kind for event in run.events].count(EventKind.RUN_PAUSED) == 1
