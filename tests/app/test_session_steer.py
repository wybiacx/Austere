from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from austere.app.runtime import AgentRuntimeV2
from austere.app.runtime.reminders import ReminderService
from austere.app.runtime.steer import SteerInbox
from austere.app.session import AgentSession
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.context.window import ContextWindow, TruncationReport
from austere.core.instructions import InstructionBundle
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.llm.messages import LLMMessage, TextBlock, llm_message_text
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.graph import ConditionalRoute, Edge, Graph
from austere.core.orchestration.node import NodeResult
from austere.core.orchestration.nodes.context_gate_node import ContextGateNode
from austere.core.orchestration.nodes.human_node import HumanNode
from austere.core.prompts.catalog import COMPACT_TASK_MESSAGE
from austere.core.runtime.compaction_state import COMPACT_COMPLETED_KEY
from austere.core.runtime.event import EventKind
from austere.core.runtime.plan import is_plan_active
from austere.core.runtime.run import Run
from austere.core.runtime.step import Step, StepOutput
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.implementations.user_question import AskUserQuestionResult
from austere.core.tools.implementations.user_question.provider import build_user_question_provider
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.runtime_reminder_tools import _tool_call_chunks


def _runtime(tmp_path, llm) -> AgentRuntimeV2:
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instructions=InstructionBundle(),
    )
    runtime.models.router = SingleModelRouter(llm)
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())
    return runtime


class _ScriptedLLM:
    """Each call runs ``hooks[n]`` (if any) mid-stream, then answers ``replies[n]``.

    A reply is either final text or a list of stream chunks (tool calls).
    """

    def __init__(self, replies, hooks=None):
        self.replies = list(replies)
        self.hooks = dict(hooks or {})
        self.requests: list[list] = []

    async def generate_stream(self, messages, tools=None, **kwargs):
        index = len(self.requests)
        self.requests.append(list(messages))
        if index in self.hooks:
            self.hooks[index]()
        reply = self.replies[min(index, len(self.replies) - 1)]
        if isinstance(reply, str):
            yield StreamChunk(delta_type="text", text=reply)
        else:
            for chunk in reply:
                yield chunk
        yield StreamChunk(delta_type="done", usage={"total_tokens": 3})


def _user_messages(runtime):
    return [
        item
        for item in runtime.history.items(kind=HistoryItemKind.MESSAGE)
        if item.content.role == "user" and not item.metadata.runtime_reminder
    ]


def _record_checkpoint_kinds(runtime) -> list[str]:
    kinds: list[str] = []
    original = runtime.persistence.create_run_checkpoint

    def recording(**kwargs):
        kinds.append(kwargs.get("kind", ""))
        return original(**kwargs)

    runtime.persistence.create_run_checkpoint = recording
    return kinds


@pytest.mark.asyncio
@pytest.mark.parametrize("plan", [False, True])
async def test_steer_at_final_answer_continues_the_same_turn(tmp_path, plan):
    session: AgentSession
    statuses = []
    llm = _ScriptedLLM(
        ["first answer", "revised answer"],
        hooks={0: lambda: statuses.append(session.accept_steer("also cover edge cases"))},
    )
    runtime = _runtime(tmp_path, llm)
    session = AgentSession(runtime)
    checkpoint_kinds = _record_checkpoint_kinds(runtime)

    if plan:
        result = await session.submit_plan("design it")
    else:
        result = await session.submit_message("do it")

    assert result.status == "ok"
    assert statuses[0].status == "accepted"
    assert len(llm.requests) == 2
    # The second model call sees the steer as the latest user message.
    assert llm_message_text(llm.requests[1][-1]) == "also cover edge cases"
    steer = _user_messages(runtime)[-1]
    assert steer.metadata.steer is True
    assert checkpoint_kinds.count("turn_start") == 1
    assert is_plan_active(runtime.run.state) is plan
    kinds = [event.kind for event in runtime.run.events]
    assert kinds.count(EventKind.TURN_FINISHED) == 1
    assert kinds.count(EventKind.RUN_PAUSED) == 1
    [steered] = [event for event in runtime.run.events if event.kind is EventKind.USER_STEERED]
    assert steered.payload == {"steer_id": statuses[0].steer_id, "text": "also cover edge cases"}
    assert steered.step_id == ""
    assert runtime.run.state.current_node == "human"
    assert session.accept_steer("late").status == "no_turn"
    assert session.take_returned_steers() == ()


@pytest.mark.asyncio
async def test_steer_during_interaction_wait_lands_after_the_batch(tmp_path):
    session: AgentSession
    statuses = []

    class Interactions:
        async def request_tool_approval(self, invocation):  # pragma: no cover - not reached
            raise AssertionError("no approval expected")

        async def request_user_questions(self, invocation):
            # The user answers the question; meanwhile a steer arrives.
            statuses.append(session.accept_steer("prefer option B"))
            return AskUserQuestionResult(answered=True, answers={"q1": {"text": "A"}})

    ask = _tool_call_chunks("call_q", "ask_user_question", {"questions": [{"text": "Which?", "choices": ["A", "B"]}]})
    llm = _ScriptedLLM([ask, "done"])
    runtime = _runtime(tmp_path, llm)
    runtime.tooling.executor = ToolExecutor(build_user_question_provider())
    session = AgentSession(runtime, interactions=Interactions())

    await session.submit_message("ask me")

    assert statuses[0].status == "accepted"
    assert len(llm.requests) == 2
    roles = [message.role for message in llm.requests[1]]
    tool_index = roles.index("tool")
    # Never between the tool_calls message and its result; last before the call.
    assert roles[tool_index - 1] == "assistant"
    assert llm_message_text(llm.requests[1][-1]) == "prefer option B"
    assert session.take_returned_steers() == ()


@pytest.mark.asyncio
async def test_acceptance_closes_with_the_final_pause(tmp_path):
    session: AgentSession
    late = []

    class Sink:
        def on_event(self, event):
            if event.kind is EventKind.RUN_PAUSED:
                late.append(session.accept_steer("too late"))

        def reset_run_events(self):
            pass

        def flush_run_events(self):
            pass

    runtime = _runtime(tmp_path, _ScriptedLLM(["answer"]))
    session = AgentSession(runtime, events=Sink())

    await session.submit_message("hi")

    # The turn is still settling, but it no longer accepts steer.
    assert late[0].status == "closed"
    assert session.take_returned_steers() == ()
    assert [message.metadata.steer for message in _user_messages(runtime)] == [False]


@pytest.mark.asyncio
async def test_stop_returns_unsent_steer(tmp_path):
    session: AgentSession
    started = asyncio.Event()

    class BlockingLLM:
        async def generate_stream(self, messages, tools=None, **kwargs):
            session.accept_steer("first")
            session.accept_steer("second")
            started.set()
            await asyncio.sleep(30)
            if False:
                yield StreamChunk(delta_type="done")

    runtime = _runtime(tmp_path, BlockingLLM())
    session = AgentSession(runtime)

    task = asyncio.create_task(session.submit_message("go"))
    await started.wait()
    assert session.request_stop() is True
    result = await task

    assert result.status == "stopped"
    assert session.take_returned_steers() == ("first", "second")
    assert session.take_returned_steers() == ()
    assert not any(item.metadata.steer for item in runtime.history.items(kind=HistoryItemKind.MESSAGE))


@pytest.mark.asyncio
async def test_error_returns_unsent_steer(tmp_path):
    session: AgentSession

    class ExplodingLLM:
        async def generate_stream(self, messages, tools=None, **kwargs):
            session.accept_steer("keep me")
            raise RuntimeError("boom")
            if False:
                yield StreamChunk(delta_type="done")

    runtime = _runtime(tmp_path, ExplodingLLM())
    session = AgentSession(runtime)

    with pytest.raises(RuntimeError, match="boom"):
        await session.submit_message("go")

    assert session.take_returned_steers() == ("keep me",)


@pytest.mark.asyncio
async def test_manual_compaction_does_not_accept_steer(tmp_path):
    session: AgentSession
    statuses = []

    class CompactLLM:
        async def generate_stream(self, messages, tools=None, **kwargs):
            if messages and llm_message_text(messages[-1]) == COMPACT_TASK_MESSAGE:
                statuses.append(session.accept_steer("during compact"))
                yield StreamChunk(delta_type="text", text="<summary>summarized</summary>")
            else:
                yield StreamChunk(delta_type="text", text="answer")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 3})

    runtime = _runtime(tmp_path, CompactLLM())
    session = AgentSession(runtime)
    await session.submit_message("hi")

    await session.compact()

    assert [status.status for status in statuses] == ["closed"]
    assert session.take_returned_steers() == ()


class _OverBudgetWhileUserTextFollowsSummary:
    """Over budget while a real user message sits after the latest summary."""

    async def build(self, history, node_id="", run_id=None, **kwargs):
        items = list(history.items())
        last_summary = max((i for i, item in enumerate(items) if item.kind == HistoryItemKind.SUMMARY), default=-1)
        fresh = any(
            item.kind == HistoryItemKind.MESSAGE and item.content.role == "user" and not item.metadata.runtime_reminder
            for item in items[last_summary + 1 :]
        )
        return ContextWindow(truncation_report=TruncationReport(overflow_tokens=100 if fresh else 0))


class _SummaryNode:
    id = "compact"

    def __init__(self):
        self.calls = 0

    async def run(self, ctx):
        self.calls += 1
        return NodeResult(summary=f"summary {self.calls}")


class _AnswerNode:
    id = "llm"

    def __init__(self):
        self.calls = 0

    async def run(self, ctx):
        self.calls += 1
        return NodeResult(llm_messages=[LLMMessage(role="assistant", content=[TextBlock("ok")])], output_text="ok")


@pytest.mark.asyncio
async def test_steer_behind_a_summary_lets_the_gate_compact_again(tmp_path):
    # A steer that lands right after a compaction is new material: the gate
    # must compact again instead of reading "the last compaction made no
    # progress" and calling the model over budget.
    history = HistoryStore()
    history.append_message(LLMMessage(role="user", content=[TextBlock("big task")]))
    run = Run(id="r", history=history)
    inbox = SteerInbox()
    inbox.open()
    inbox.accept("large pasted steer")
    compact, llm = _SummaryNode(), _AnswerNode()
    graph = Graph(
        nodes={"gate": ContextGateNode("gate"), "compact": compact, "llm": llm, "human": HumanNode("human")},
        entry="gate",
        edges=[Edge("compact", "gate"), Edge("llm", "human"), Edge("human", "gate")],
        conditional_routes=[
            ConditionalRoute("gate", lambda _run, _current, result: "compact" if result.outcome == "compact" else "llm")
        ],
    )
    reminders = ReminderService(SimpleNamespace(time_reminder=False), SimpleNamespace(run=run), None, None)
    engine = GraphEngine(
        context_builder=_OverBudgetWhileUserTextFollowsSummary(),
        input_boundary=lambda boundary_run, kind: inbox.boundary(reminders, boundary_run, kind),
    )

    await engine.run(graph, run)

    reasons = [event.payload["reason"] for event in run.events if event.kind is EventKind.PHASE_TRANSITION]
    assert reasons == ["overflow", "overflow", "within_budget"]
    assert compact.calls == 2
    assert llm.calls == 1


def test_compaction_flag_survives_a_boundary_that_injects_nothing(tmp_path):
    runtime = _runtime(tmp_path, _ScriptedLLM(["x"]))
    inbox = SteerInbox()
    inbox.open()
    run = _run_with_last_step("")
    run.state.data[COMPACT_COMPLETED_KEY] = True

    assert inbox.boundary(runtime.reminders, run, "before_model") is False
    assert run.state.data[COMPACT_COMPLETED_KEY] is True


def _run_with_last_step(outcome: str) -> Run:
    run = Run(id="r", history=HistoryStore())
    for step_id, node_id, step_outcome in (("s1", "tools", outcome), ("s2", "human", "await_human")):
        run.state.steps.append(
            Step(
                id=step_id,
                node_id=node_id,
                inputs=ContextWindow(),
                output=StepOutput(outcome=step_outcome),
                usage=None,
            )
        )
    return run


def test_approval_cancel_returns_steer_instead_of_continuing(tmp_path):
    runtime = _runtime(tmp_path, _ScriptedLLM(["x"]))
    inbox = SteerInbox()
    inbox.open()
    inbox.accept("after cancel")
    run = _run_with_last_step("approval_canceled")

    assert inbox.boundary(runtime.reminders, run, "before_pause") is False
    assert inbox.accepting is False
    assert [ticket.text for ticket in inbox.drain()] == ["after cancel"]
    assert len(run.history) == 0


def test_inbox_keeps_steer_while_a_tool_batch_is_open(tmp_path):
    from austere.core.tools.contracts.call import ToolCall

    runtime = _runtime(tmp_path, _ScriptedLLM(["x"]))
    inbox = SteerInbox()
    inbox.open()
    inbox.accept("wait for the batch")
    run = _run_with_last_step("")
    run.state.pending_tool_calls = [ToolCall(id="c1", name="echo", arguments="{}")]

    assert inbox.boundary(runtime.reminders, run, "before_model") is False
    assert inbox.accepting is True
    run.state.pending_tool_calls = []
    assert inbox.boundary(runtime.reminders, run, "before_model") is True
    [item] = list(run.history.items(kind=HistoryItemKind.MESSAGE))
    assert item.metadata.steer is True
    # Multiple steers land as separate messages in arrival order.
    inbox.accept("one")
    inbox.accept("two")
    inbox.boundary(runtime.reminders, run, "before_model")
    texts = [llm_message_text(item.content) for item in run.history.items(kind=HistoryItemKind.MESSAGE)]
    assert texts == ["wait for the batch", "one", "two"]
    inbox.accept("left over")
    assert inbox.boundary(runtime.reminders, run, "closing") is False
    assert inbox.accepting is False
    assert [ticket.text for ticket in inbox.drain()] == ["left over"]
