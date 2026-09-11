from __future__ import annotations

import pytest

from austere.app.events import NULL_RUN_EVENT_SINK
from austere.app.interactions import DENY_USER_INTERACTION_PORT
from austere.app.repl import _handle_command
from austere.app.runtime import AgentRuntimeV2
from austere.app.session import AgentSession
from austere.core.agents import build_react_graph
from austere.core.context.history_store import HistoryItemKind
from austere.core.llm import StreamChunk
from austere.core.orchestration.engine import GraphEngine
from austere.core.persistence.plan_file import PLAN_URI_PREFIX
from austere.core.runtime.plan import (
    get_plan_task,
    is_plan_active,
    plan_entered_by,
)
from austere.core.tools.contracts.approval import ToolApprovalResult
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.result import ToolTerminationKind
from austere.core.tools.implementations.plan_mode import (
    ENTER_PLAN_MODE_TOOL,
    EXIT_PLAN_MODE_TOOL,
    WRITE_PLAN_TOOL,
)
from austere.core.tools.implementations.user_question import (
    ASK_USER_QUESTION_TOOL,
)
from tests.helpers.llm_messages import llm_text
from tests.helpers.plan_mode import (
    _is_planning,
    _plan_text,
    _runtime,
    _SilentReplUI,
    _tool_call_chunks,
)


class _ApprovalScript:
    """Approval callback fed by a list of ToolApprovalResult (exit_plan_mode only)."""

    def __init__(self, results: list[ToolApprovalResult]):
        self.results = list(results)
        self.invocations: list[ToolInvocation] = []

    def __call__(self, invocation: ToolInvocation) -> ToolApprovalResult:
        self.invocations.append(invocation)
        if self.results:
            return self.results.pop(0)
        return ToolApprovalResult(approved=True, continue_batch=True, continue_graph=True)


def _approve() -> ToolApprovalResult:
    return ToolApprovalResult(approved=True, continue_batch=True, continue_graph=True)


def _deny_with_feedback(feedback: str) -> ToolApprovalResult:
    return ToolApprovalResult(approved=False, feedback=feedback, continue_batch=False, continue_graph=True)


async def _run_graph(runtime: AgentRuntimeV2, approval: _ApprovalScript, *, max_auto_steps: int = 30) -> None:
    runtime.executor.approval_callback = approval
    runtime.executor.approval_flow.approval_callback = approval
    llm_context, compact_context = runtime.build_context_builders()
    graph = build_react_graph(
        runtime.model_router,
        runtime.executor,
        llm_context=llm_context,
        compact_context=compact_context,
    )
    await GraphEngine(
        max_auto_steps=max_auto_steps,
        tool_reminder_provider=runtime.collect_tool_reminders,
        summary_reminder_provider=runtime.collect_summary_reminders,
    ).run(graph, runtime.run)


@pytest.mark.asyncio
async def test_plan_flow_revise_then_approve_executes_in_same_run(tmp_path):
    calls: list[str] = []
    runtime = _runtime(tmp_path, calls=calls)
    approval = _ApprovalScript([_deny_with_feedback("add retry logic"), _approve()])
    runtime.begin_plan_turn("ship the feature")

    await _run_graph(runtime, approval)

    # Planner explored read-only; the batched write tool never existed here.
    assert calls == ["read:config.toml"]
    # Two review rounds: v1 denied with feedback, v2 approved.
    assert [invocation.tool_name for invocation in approval.invocations] == [
        EXIT_PLAN_MODE_TOOL,
        EXIT_PLAN_MODE_TOOL,
    ]
    # The exit call carries no plan text; the reviewer sees the plan file via
    # the preview channel, and the file itself holds the latest revision.
    assert approval.invocations[0].arguments == {}
    assert approval.invocations[0].preview.content == _plan_text(1)
    assert approval.invocations[1].preview.content == _plan_text(2)
    assert runtime.plan_file_store.read_text(runtime.run.id, "plan-1.md") == _plan_text(2)

    # The denied observation carries the user's feedback to the model.
    observations = [
        item.content
        for item in runtime.history.items(kind=HistoryItemKind.TOOL_RESULT)
        if item.content.tool_name == EXIT_PLAN_MODE_TOOL
    ]
    assert observations[0].result.status == "denied"
    assert "add retry logic" in observations[0].result.text
    assert observations[1].result.status == "ok"

    # Approved exit turned the flag off and execution continued in-run.
    assert is_plan_active(runtime.run.state) is False
    assert {step.node_id for step in runtime.run.state.steps} <= {"gate", "llm", "tools", "human"}
    transcript = "\n".join(
        str(llm_text(item.content) or "") for item in runtime.history.items(kind=HistoryItemKind.MESSAGE)
    )
    assert "executing approved plan" in transcript


@pytest.mark.asyncio
async def test_plan_mode_persists_across_ordinary_turns(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.begin_plan_turn("plan the migration")
    assert is_plan_active(runtime.run.state) is True
    assert plan_entered_by(runtime.run.state) == "user"

    runtime.begin_turn("actually, prefer the low-risk path")
    assert is_plan_active(runtime.run.state) is True

    assert runtime.exit_plan_mode() is True
    assert is_plan_active(runtime.run.state) is False
    assert runtime.exit_plan_mode() is False


def test_begin_plan_turn_appends_plain_user_message(tmp_path):
    runtime = _runtime(tmp_path)
    run = runtime.begin_plan_turn("draft a migration plan")

    assert is_plan_active(run.state) is True
    assert get_plan_task(run.state) == "draft a migration plan"
    last = next(item for item in runtime.history.items() if not item.metadata.runtime_reminder)
    assert last.metadata.plan_internal is False
    assert last.metadata.node_id == ""
    assert llm_text(last.content) == "draft a migration plan"


class BatchedEnterLLM:
    """Batches enter_plan_mode with a trailing side-effect call."""

    async def generate_stream(self, messages, tools=None, **kwargs):
        tool_names = {schema.name for schema in tools or []}
        transcript = "\n".join(str(llm_text(message) or "") for message in messages)
        if _is_planning(messages):
            if f"wrote {PLAN_URI_PREFIX}" not in transcript:
                chunks = _tool_call_chunks("write_plan_1", WRITE_PLAN_TOOL, {"content": _plan_text(1)})
            else:
                chunks = _tool_call_chunks("exit_1", EXIT_PLAN_MODE_TOOL, {})
            for chunk in chunks:
                yield chunk
        elif ENTER_PLAN_MODE_TOOL in tool_names and not any(message.role == "tool" for message in messages):
            for chunk in _tool_call_chunks("plan_1", ENTER_PLAN_MODE_TOOL, {"task": "refactor the module"}):
                yield chunk
            for chunk in _tool_call_chunks("write_1", "write_file", {"path": "out.txt"}, index=1):
                yield chunk
        else:
            yield StreamChunk(delta_type="text", text="executing approved plan")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


@pytest.mark.asyncio
async def test_enter_plan_mode_cancels_same_batch_side_effect_tools(tmp_path):
    calls: list[str] = []
    runtime = _runtime(tmp_path, llm=BatchedEnterLLM(), calls=calls)
    approval = _ApprovalScript([_approve()])
    runtime.begin_turn("refactor the module")

    await _run_graph(runtime, approval)

    assert not [call for call in calls if call.startswith("write:")]
    canceled = [
        item.content
        for item in runtime.history.items(kind=HistoryItemKind.TOOL_RESULT)
        if item.content.tool_name == "write_file"
    ]
    assert len(canceled) == 1
    assert canceled[0].result.status == "denied"
    assert canceled[0].result.termination.kind == ToolTerminationKind.CANCELED
    assert "stopped the tool batch" in canceled[0].result.text
    # Agent-initiated entry went through, the plan was reviewed, execution ran.
    assert is_plan_active(runtime.run.state) is False
    assert get_plan_task(runtime.run.state) == ""
    assert [invocation.tool_name for invocation in approval.invocations] == [EXIT_PLAN_MODE_TOOL]


class BatchedExitLLM:
    """In plan mode, batches exit_plan_mode with a trailing read call."""

    async def generate_stream(self, messages, tools=None, **kwargs):
        transcript = "\n".join(str(llm_text(message) or "") for message in messages)
        if _is_planning(messages):
            if f"wrote {PLAN_URI_PREFIX}" not in transcript:
                for chunk in _tool_call_chunks("write_plan_1", WRITE_PLAN_TOOL, {"content": _plan_text(1)}):
                    yield chunk
            else:
                for chunk in _tool_call_chunks("exit_1", EXIT_PLAN_MODE_TOOL, {}):
                    yield chunk
                for chunk in _tool_call_chunks("read_1", "read_file", {"path": "late.toml"}, index=1):
                    yield chunk
        else:
            yield StreamChunk(delta_type="text", text="executing approved plan")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


@pytest.mark.asyncio
async def test_exit_plan_mode_stop_batch_cancels_trailing_calls(tmp_path):
    calls: list[str] = []
    runtime = _runtime(tmp_path, llm=BatchedExitLLM(), calls=calls)
    approval = _ApprovalScript([_approve()])
    runtime.begin_plan_turn("plan then exit")

    await _run_graph(runtime, approval)

    assert "read:late.toml" not in calls
    trailing = [
        item.content
        for item in runtime.history.items(kind=HistoryItemKind.TOOL_RESULT)
        if item.content.tool_name == "read_file"
    ]
    assert trailing and trailing[0].result.status == "denied"
    assert "stopped the tool batch" in trailing[0].result.text
    assert is_plan_active(runtime.run.state) is False


@pytest.mark.asyncio
async def test_headless_plan_denied_exit_stops_run_without_executing(tmp_path):
    calls: list[str] = []
    runtime = _runtime(tmp_path, calls=calls)

    session = AgentSession(
        runtime,
        events=NULL_RUN_EVENT_SINK,
        interactions=DENY_USER_INTERACTION_PORT,
    )
    await _handle_command("@planner draft a release plan", session, _SilentReplUI())

    # The deny port never approves exit_plan_mode: the run stops, the plan is
    # never executed, and plan mode stays on for a future attended session.
    assert runtime.run.state.done is True
    assert is_plan_active(runtime.run.state) is True
    transcript = "\n".join(
        str(llm_text(item.content) or "") for item in runtime.history.items(kind=HistoryItemKind.MESSAGE)
    )
    assert "executing approved plan" not in transcript
    observations = [
        item.content
        for item in runtime.history.items(kind=HistoryItemKind.TOOL_RESULT)
        if item.content.tool_name == EXIT_PLAN_MODE_TOOL
    ]
    assert observations and observations[-1].result.status == "denied"


class ClarifyingPlanLLM:
    """Asks a user question during planning before drafting the plan."""

    async def generate_stream(self, messages, tools=None, **kwargs):
        transcript = "\n".join(str(llm_text(message) or "") for message in messages)
        if _is_planning(messages):
            if not any(message.role == "tool" for message in messages):
                questions = {
                    "questions": [
                        {
                            "id": "risk",
                            "question": "What risk level?",
                            "mode": "single",
                            "options": [
                                {"id": "low", "label": "Low risk"},
                                {"id": "fast", "label": "Fast rollout"},
                            ],
                            "why": "Risk tolerance changes the rollout plan.",
                        }
                    ]
                }
                chunks = _tool_call_chunks("question_1", ASK_USER_QUESTION_TOOL, questions)
            elif f"wrote {PLAN_URI_PREFIX}" not in transcript:
                chunks = _tool_call_chunks("write_plan_1", WRITE_PLAN_TOOL, {"content": _plan_text(1)})
            else:
                chunks = _tool_call_chunks("exit_1", EXIT_PLAN_MODE_TOOL, {})
            for chunk in chunks:
                yield chunk
        else:
            yield StreamChunk(delta_type="text", text="executing approved plan")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


@pytest.mark.asyncio
async def test_headless_plan_user_question_denial_does_not_hang(tmp_path):
    from austere.app.runners import run_plan_v2

    runtime = _runtime(tmp_path, llm=ClarifyingPlanLLM())

    await run_plan_v2(
        runtime,
        "ship the migration",
        interactions=DENY_USER_INTERACTION_PORT,
    )

    assert runtime.run.state.done is True
    observations = [
        item.content
        for item in runtime.run.history.items(kind=HistoryItemKind.TOOL_RESULT)
        if item.content.tool_name == ASK_USER_QUESTION_TOOL
    ]
    assert observations
    assert observations[-1].result.status == "denied"
    assert runtime.can_resume() is False
