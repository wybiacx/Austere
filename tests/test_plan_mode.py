from __future__ import annotations

import asyncio

import pytest

from austere.app.events import NULL_RUN_EVENT_SINK
from austere.app.interactions import DENY_USER_INTERACTION_PORT
from austere.app.repl import _handle_command
from austere.app.runtime import REMOVED_PLAN_NODES, AgentRuntimeV2
from austere.app.session import AgentSession
from austere.core.agents import build_react_graph
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.instructions import InstructionBundle
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.orchestration.engine import GraphEngine
from austere.core.runtime.plan import (
    PLAN_ENTER_USED_KEY,
    activate_plan_mode,
    deactivate_plan_mode,
    get_plan_task,
    is_plan_active,
    normalize_plan_state,
    plan_entered_by,
)
from austere.core.runtime.run import Run
from austere.core.tools.assembly.first_party import FirstPartyToolConfig, build_first_party_provider
from austere.core.tools.contracts.approval import ToolApprovalResult
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.provider import RiskLevel, ToolPlanning
from austere.core.tools.contracts.result import ToolTerminationKind
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.planning_scope import planner_llm_tools
from austere.core.tools.flow.policy import (
    ApprovalMode,
    PolicyDecision,
    PolicySet,
    build_default_tool_policy,
)
from austere.core.tools.implementations.plan_mode import (
    ENTER_PLAN_MODE_TOOL,
    EXIT_PLAN_MODE_TOOL,
    build_plan_mode_provider,
)
from austere.core.tools.implementations.shell.bash_prefix_approval import BashApprovalPrefixStore
from austere.core.tools.implementations.tasks import TASK_TOOL_NAMES, build_tasks_provider
from austere.core.tools.implementations.user_question import (
    ASK_USER_QUESTION_SCHEMA,
    ASK_USER_QUESTION_TOOL,
    ask_user_question,
    preflight_ask_user_question,
)
from austere.core.tools.providers import FilteredToolProvider, ToolSelection
from austere.core.tools.providers.composite import CompositeToolProvider
from austere.core.tools.providers.local import LocalToolProvider
from tests.llm_helpers import llm_from_dict, llm_text

PLAN_SYSTEM_MARKER = "You are Austere in plan mode"


class _SilentReplUI:
    async def wait_for_stop_signal(self):
        await asyncio.Future()

    def print_info(self, message: str) -> None:
        pass

    def print_error(self, message: str) -> None:
        pass

    def print_blank(self) -> None:
        pass


def _provider(calls: list[str] | None = None) -> LocalToolProvider:
    calls = calls if calls is not None else []
    provider = LocalToolProvider()
    provider.register(
        "read_file",
        "Read a file.",
        {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        lambda path: calls.append(f"read:{path}") or "config",
        risk=RiskLevel.READS_FS,
    )
    provider.register(
        "write_file",
        "Write a file.",
        {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        lambda path: calls.append(f"write:{path}") or "wrote",
        risk=RiskLevel.WRITES_FS,
    )
    provider.register(
        ASK_USER_QUESTION_TOOL,
        "Ask the user a question.",
        ASK_USER_QUESTION_SCHEMA,
        ask_user_question,
        risk=RiskLevel.USER_INPUT,
        preflight=preflight_ask_user_question,
    )
    provider.register(
        "web_search",
        "Search the web.",
        {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        lambda query: calls.append(f"network:{query}") or "searched",
        risk=RiskLevel.NETWORK,
    )
    provider.register(
        "bash_output",
        "Read new output from a background bash task.",
        {"type": "object", "properties": {"task_id": {"type": "string"}}, "required": ["task_id"]},
        lambda task_id: calls.append(f"bash_output:{task_id}") or "output",
        risk=RiskLevel.READS_FS,
        planning=ToolPlanning(available=False),
    )
    return provider


def _plan_executor(
    run: Run,
    calls: list[str] | None = None,
    *,
    policy: PolicySet | None = None,
    approval_callback=None,
    user_question_callback=None,
) -> ToolExecutor:
    provider = CompositeToolProvider([_provider(calls), build_plan_mode_provider(lambda: run.state.data)])
    return ToolExecutor(
        provider,
        policy=policy or build_default_tool_policy(),
        approval_callback=approval_callback,
        user_question_callback=user_question_callback,
        plan_state_provider=lambda: run.state,
    )


def _runtime(tmp_path, llm=None, calls: list[str] | None = None) -> AgentRuntimeV2:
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
    runtime.model_router = SingleModelRouter(llm or PlanFlowLLM())
    runtime.executor = _plan_executor(runtime.run, calls)
    return runtime


def _plan_text(version: int) -> str:
    if version == 1:
        return "Plan v1\n1. Read config\n2. Call API"
    return "Plan v2\n1. Read config\n2. Call API with retry"


class PlanFlowLLM:
    """Plan-mode aware fake: read → exit_plan_mode(plan) → execute after approval."""

    def __init__(self):
        self.calls = []

    async def generate_stream(self, messages, tools=None, **kwargs):
        system = llm_text(messages[0])
        self.calls.append((system, messages, tools, kwargs))
        transcript = "\n".join(str(llm_text(message) or "") for message in messages)
        if PLAN_SYSTEM_MARKER in system:
            if not any(message.role == "tool" for message in messages):
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="read_1")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="read_file")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"path": "config.toml"}')
            else:
                plan = _plan_text(2 if "add retry logic" in transcript else 1)
                args = plan.replace("\n", "\\n")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="exit_1")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name=EXIT_PLAN_MODE_TOOL)
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args=f'{{"plan": "{args}"}}')
        else:
            yield StreamChunk(delta_type="text", text="executing approved plan")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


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


# ── exit_plan_mode tool ──────────────────────────────────────────────────────


def test_exit_plan_mode_requires_active_plan_mode_and_plan_text():
    data: dict = {}
    provider = build_plan_mode_provider(lambda: data)

    empty = asyncio.run(provider.invoke(EXIT_PLAN_MODE_TOOL, {"plan": "   "}))
    assert empty.status == "error"
    assert empty.stop_batch is True

    inactive = asyncio.run(provider.invoke(EXIT_PLAN_MODE_TOOL, {"plan": "Plan"}))
    assert inactive.status == "error"
    assert "Not in plan mode" in inactive.text
    assert inactive.stop_batch is True

    state = _StateData(data)
    activate_plan_mode(state, "task")
    ok = asyncio.run(provider.invoke(EXIT_PLAN_MODE_TOOL, {"plan": "Plan\n1. Do it"}))
    assert ok.status == "ok"
    assert "approved" in ok.text
    assert ok.stop_batch is True
    assert is_plan_active(state) is False


class _StateData:
    __slots__ = ("data",)

    def __init__(self, data: dict):
        self.data = data


def test_enter_plan_mode_activates_flag_and_denies_reentry():
    data: dict = {}
    provider = build_plan_mode_provider(lambda: data)
    state = _StateData(data)

    ok = asyncio.run(provider.invoke(ENTER_PLAN_MODE_TOOL, {"task": "first entry"}))
    assert ok.status == "ok"
    assert ok.stop_batch is True
    assert is_plan_active(state) is True
    assert get_plan_task(state) == "first entry"
    assert plan_entered_by(state) == "agent"

    denied = asyncio.run(provider.invoke(ENTER_PLAN_MODE_TOOL, {"task": "second entry"}))
    assert denied.status == "denied"
    assert "Already in plan mode" in denied.text
    assert denied.stop_batch is True


def test_enter_plan_mode_rejects_empty_task():
    provider = build_plan_mode_provider(dict)
    result = asyncio.run(provider.invoke(ENTER_PLAN_MODE_TOOL, {"task": "   "}))
    assert result.status == "error"
    assert result.stop_batch is True


def test_enter_plan_mode_limited_to_once_per_turn_and_reset_by_begin_turn(tmp_path):
    runtime = _runtime(tmp_path)
    data = runtime.run.state.data
    provider = build_plan_mode_provider(lambda: data)

    first = asyncio.run(provider.invoke(ENTER_PLAN_MODE_TOOL, {"task": "first entry"}))
    assert first.status == "ok"
    deactivate_plan_mode(runtime.run.state)  # simulate an approved exit

    second = asyncio.run(provider.invoke(ENTER_PLAN_MODE_TOOL, {"task": "second entry"}))
    assert second.status == "denied"
    assert "already entered this turn" in second.text
    assert second.stop_batch is True

    runtime.begin_turn("next user input")
    assert PLAN_ENTER_USED_KEY not in runtime.run.state.data
    third = asyncio.run(provider.invoke(ENTER_PLAN_MODE_TOOL, {"task": "third entry"}))
    assert third.status == "ok"


def test_first_party_assembly_registers_exit_always_and_enter_by_flag(tmp_path):
    without_state = build_first_party_provider(FirstPartyToolConfig(tool_mode="host", workspace=[str(tmp_path)]))
    names = {definition.name for definition in without_state.list()}
    assert ENTER_PLAN_MODE_TOOL not in names
    assert EXIT_PLAN_MODE_TOOL not in names

    with_enter = build_first_party_provider(
        FirstPartyToolConfig(tool_mode="host", workspace=[str(tmp_path)], plan_state_provider=dict)
    )
    names = {definition.name for definition in with_enter.list()}
    assert ENTER_PLAN_MODE_TOOL in names
    assert EXIT_PLAN_MODE_TOOL in names

    no_enter = build_first_party_provider(
        FirstPartyToolConfig(
            tool_mode="host",
            workspace=[str(tmp_path)],
            plan_state_provider=dict,
            enter_plan_mode_enabled=False,
        )
    )
    names = {definition.name for definition in no_enter.list()}
    assert ENTER_PLAN_MODE_TOOL not in names
    assert EXIT_PLAN_MODE_TOOL in names


# ── policy ───────────────────────────────────────────────────────────────────


def _invocation(name: str, arguments: dict | None = None) -> ToolInvocation:
    return ToolInvocation(tool_name=name, arguments=arguments or {}, run_id="run", node_id="tools")


def test_default_policy_requires_review_for_exit_plan_mode():
    policy = build_default_tool_policy()
    result = policy.decide(_invocation(EXIT_PLAN_MODE_TOOL, {"plan": "Plan"}))
    assert result.decision == PolicyDecision.REQUIRE_APPROVAL
    assert result.rule_name == "plan_exit_requires_review"

    # SAFE risk: manual and fs_auto prompt the human; auto auto-approves.
    invocation = _invocation(EXIT_PLAN_MODE_TOOL, {"plan": "Plan"})
    assert policy.should_auto_approve(invocation) is False
    policy.approval_mode = ApprovalMode.FS_AUTO
    assert policy.should_auto_approve(invocation) is False
    policy.approval_mode = ApprovalMode.AUTO
    assert policy.should_auto_approve(invocation) is True


def test_exit_plan_mode_rule_survives_bash_prefix_policy_rebuild(tmp_path):
    policy = build_default_tool_policy()
    store = BashApprovalPrefixStore(tmp_path)
    store.add("git status *")
    store.install_into_policy(policy)

    result = policy.decide(_invocation(EXIT_PLAN_MODE_TOOL, {"plan": "Plan"}))
    assert result.decision == PolicyDecision.REQUIRE_APPROVAL
    assert result.rule_name == "plan_exit_requires_review"


# ── executor plan-mode enforcement ───────────────────────────────────────────


def test_executor_denies_non_planner_tools_while_plan_active():
    run = Run(id="run_enforce", history=HistoryStore())
    executor = _plan_executor(run)
    activate_plan_mode(run.state, "task")

    denied = executor.evaluate_policy(_invocation("write_file", {"path": "x"}))
    assert denied.decision == PolicyDecision.DENY
    assert denied.rule_name == "planner_read_only_tools"

    network = executor.evaluate_policy(_invocation("web_search", {"query": "q"}))
    assert network.decision == PolicyDecision.DENY

    unavailable = executor.evaluate_policy(_invocation("bash_output", {"task_id": "t"}))
    assert unavailable.decision == PolicyDecision.DENY

    read = executor.evaluate_policy(_invocation("read_file", {"path": "x"}))
    assert read.decision == PolicyDecision.ALLOW

    question = executor.evaluate_policy(_invocation(ASK_USER_QUESTION_TOOL, {"questions": []}))
    assert question.decision == PolicyDecision.ALLOW

    exit_result = executor.evaluate_policy(_invocation(EXIT_PLAN_MODE_TOOL, {"plan": "Plan"}))
    assert exit_result.decision == PolicyDecision.REQUIRE_APPROVAL


def test_executor_denies_exit_plan_mode_when_inactive():
    run = Run(id="run_inactive", history=HistoryStore())
    executor = _plan_executor(run)

    result = executor.evaluate_policy(_invocation(EXIT_PLAN_MODE_TOOL, {"plan": "Plan"}))
    assert result.decision == PolicyDecision.DENY
    assert result.rule_name == "plan_exit_requires_plan_mode"

    # Ordinary tools follow the normal policy when the flag is off.
    write = executor.evaluate_policy(_invocation("write_file", {"path": "x"}))
    assert write.decision == PolicyDecision.REQUIRE_APPROVAL


def test_executor_plan_mode_blocks_out_of_scope_and_failing_resolver_reads(tmp_path):
    from austere.core.tools.implementations.filesystem import build_filesystem_provider

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "inside.txt").write_text("data")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")

    run = Run(id="run_scope", history=HistoryStore())
    provider = CompositeToolProvider(
        [build_filesystem_provider(mode="host", workspace=[str(ws)]), build_plan_mode_provider(lambda: run.state.data)]
    )
    executor = ToolExecutor(
        provider,
        policy=build_default_tool_policy(),
        plan_state_provider=lambda: run.state,
    )
    activate_plan_mode(run.state, "task")

    in_scope = executor.evaluate_policy(_invocation("read_file", {"file_path": str(ws / "inside.txt")}))
    assert in_scope.decision == PolicyDecision.ALLOW

    out_of_scope = executor.evaluate_policy(_invocation("read_file", {"file_path": str(outside)}))
    assert out_of_scope.decision == PolicyDecision.DENY
    assert out_of_scope.rule_name == "planner_read_only_tools"


def test_executor_plan_mode_fails_closed_on_throwing_resolver():
    def _boom(_arguments):
        raise RuntimeError("resolver failure")

    provider = LocalToolProvider()
    provider.register(
        "flaky_read",
        "Read with a broken resolver.",
        {"type": "object", "properties": {}},
        lambda: "data",
        risk=RiskLevel.READS_FS,
        resolve_risk=_boom,
    )
    run = Run(id="run_flaky", history=HistoryStore())
    executor = ToolExecutor(
        CompositeToolProvider([provider, build_plan_mode_provider(lambda: run.state.data)]),
        policy=build_default_tool_policy(),
        plan_state_provider=lambda: run.state,
    )
    activate_plan_mode(run.state, "task")

    result = executor.evaluate_policy(_invocation("flaky_read"))
    assert result.decision == PolicyDecision.DENY


def test_planner_llm_tools_projection(tmp_path):
    provider = build_first_party_provider(
        FirstPartyToolConfig(
            tool_mode="host",
            workspace=[str(tmp_path)],
            task_state_provider=dict,
            plan_state_provider=dict,
        )
    )
    names = {schema.name for schema in planner_llm_tools(provider)}
    assert EXIT_PLAN_MODE_TOOL in names
    assert ENTER_PLAN_MODE_TOOL not in names
    assert "read_file" in names
    assert "write_file" not in names
    assert "bash" not in names and "shell" not in names
    assert "bash_output" not in names and "shell_output" not in names
    # Task tracking is an execution concern: none of the task tools (SAFE but
    # not side-effect free) belong to the plan-mode surface.
    assert names.isdisjoint(TASK_TOOL_NAMES)


def test_executor_plan_mode_denies_all_task_tools():
    run = Run(id="run_tasks", history=HistoryStore())
    provider = CompositeToolProvider(
        [
            build_tasks_provider(lambda: run.state.data),
            build_plan_mode_provider(lambda: run.state.data),
        ]
    )
    executor = ToolExecutor(
        provider,
        policy=build_default_tool_policy(),
        plan_state_provider=lambda: run.state,
    )
    activate_plan_mode(run.state, "task")

    arguments = {
        "task_create": {"subject": "s", "description": "d"},
        "task_list": {},
        "task_get": {"taskId": "1"},
        "task_update": {"taskId": "1", "status": "deleted"},
    }
    for name in TASK_TOOL_NAMES:
        result = executor.evaluate_policy(_invocation(name, arguments[name]))
        assert result.decision == PolicyDecision.DENY
        assert result.rule_name == "planner_read_only_tools"


# ── context switcher ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_context_switcher_swaps_profile_and_tools(tmp_path):
    runtime = _runtime(tmp_path)
    llm_context, _compact = runtime.build_context_builders()
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "hello"}))

    react_window = await llm_context.build(runtime.history, node_id="llm", run_id=runtime.run.id)
    react_system = llm_text(react_window.llm_messages[0])
    react_tools = {schema.name for schema in react_window.llm_tools or []}
    assert PLAN_SYSTEM_MARKER not in react_system
    assert EXIT_PLAN_MODE_TOOL not in react_tools
    assert "write_file" in react_tools

    activate_plan_mode(runtime.run.state, "plan it")
    plan_window = await llm_context.build(runtime.history, node_id="llm", run_id=runtime.run.id)
    plan_system = llm_text(plan_window.llm_messages[0])
    plan_tools = {schema.name for schema in plan_window.llm_tools or []}
    assert PLAN_SYSTEM_MARKER in plan_system
    assert EXIT_PLAN_MODE_TOOL in plan_tools
    assert ENTER_PLAN_MODE_TOOL not in plan_tools
    assert "write_file" not in plan_tools

    # gate and llm share the same switcher instance.
    gate_window = await llm_context.build(runtime.history, node_id="gate", run_id=runtime.run.id)
    assert {schema.name for schema in gate_window.llm_tools or []} == plan_tools

    deactivate_plan_mode(runtime.run.state)
    back = await llm_context.build(runtime.history, node_id="llm", run_id=runtime.run.id)
    assert EXIT_PLAN_MODE_TOOL not in {schema.name for schema in back.llm_tools or []}


# ── end-to-end graph flows ───────────────────────────────────────────────────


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
    await GraphEngine(max_auto_steps=max_auto_steps).run(graph, runtime.run)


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
    assert approval.invocations[0].arguments["plan"] == _plan_text(1)
    assert approval.invocations[1].arguments["plan"] == _plan_text(2)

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
    last = list(runtime.history.items())[-1]
    assert last.metadata.plan_internal is False
    assert last.metadata.node_id == ""
    assert llm_text(last.content) == "draft a migration plan"


class BatchedEnterLLM:
    """Batches enter_plan_mode with a trailing side-effect call."""

    async def generate_stream(self, messages, tools=None, **kwargs):
        system = llm_text(messages[0])
        tool_names = {schema.name for schema in tools or []}
        if PLAN_SYSTEM_MARKER in system:
            plan = _plan_text(1).replace("\n", "\\n")
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="exit_1")
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name=EXIT_PLAN_MODE_TOOL)
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args=f'{{"plan": "{plan}"}}')
        elif ENTER_PLAN_MODE_TOOL in tool_names and not any(message.role == "tool" for message in messages):
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="plan_1")
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name=ENTER_PLAN_MODE_TOOL)
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"task": "refactor the module"}')
            yield StreamChunk(delta_type="tool_call", tool_index=1, tool_id="write_1")
            yield StreamChunk(delta_type="tool_call", tool_index=1, tool_name="write_file")
            yield StreamChunk(delta_type="tool_call", tool_index=1, tool_args='{"path": "out.txt"}')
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
        system = llm_text(messages[0])
        if PLAN_SYSTEM_MARKER in system:
            plan = _plan_text(1).replace("\n", "\\n")
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="exit_1")
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name=EXIT_PLAN_MODE_TOOL)
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args=f'{{"plan": "{plan}"}}')
            yield StreamChunk(delta_type="tool_call", tool_index=1, tool_id="read_1")
            yield StreamChunk(delta_type="tool_call", tool_index=1, tool_name="read_file")
            yield StreamChunk(delta_type="tool_call", tool_index=1, tool_args='{"path": "late.toml"}')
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


# ── headless safety ──────────────────────────────────────────────────────────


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
        system = llm_text(messages[0])
        if PLAN_SYSTEM_MARKER in system:
            if not any(message.role == "tool" for message in messages):
                args = (
                    '{"questions": [{"id": "risk", "question": "What risk level?", "mode": "single",'
                    ' "options": [{"id": "low", "label": "Low risk"}, {"id": "fast", "label": "Fast rollout"}],'
                    ' "why": "Risk tolerance changes the rollout plan."}]}'
                )
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="question_1")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name=ASK_USER_QUESTION_TOOL)
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args=args)
            else:
                plan = _plan_text(1).replace("\n", "\\n")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="exit_1")
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name=EXIT_PLAN_MODE_TOOL)
                yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args=f'{{"plan": "{plan}"}}')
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
        events=NULL_RUN_EVENT_SINK,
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


# ── legacy snapshots ─────────────────────────────────────────────────────────


def test_normalize_plan_state_clears_legacy_review_loop_state():
    run = Run(id="run_legacy", history=HistoryStore())
    run.state.data["plan"] = {
        "active": True,
        "status": "drafting",
        "plan_id": "abc",
        "request": "old task",
        "current": "Plan v1",
        "version": 1,
    }
    normalize_plan_state(run.state)
    assert is_plan_active(run.state) is False

    # The new shape passes through untouched.
    activate_plan_mode(run.state, "new task")
    normalize_plan_state(run.state)
    assert is_plan_active(run.state) is True
    assert get_plan_task(run.state) == "new task"


def test_can_resume_degrades_for_removed_plan_nodes(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.run.state.done = False
    for node in sorted(REMOVED_PLAN_NODES):
        runtime.run.state.current_node = node
        assert runtime.can_resume() is False
    runtime.run.state.current_node = "tools"
    assert runtime.can_resume() is True


def test_load_run_normalizes_legacy_plan_state(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.begin_turn("hello")
    runtime.run.state.data["plan"] = {"active": True, "status": "drafting", "current": "Plan v1"}
    runtime.run.state.current_node = "plan_draft"
    snapshot = runtime.save_run()

    runtime.load_run(snapshot.run_id)

    assert is_plan_active(runtime.run.state) is False
    assert runtime.can_resume() is False


def test_resume_warnings_flag_removed_plan_nodes(tmp_path):
    runtime = _runtime(tmp_path)
    session = AgentSession(runtime)
    runtime.begin_turn("hello")
    runtime.run.state.current_node = "plan_review"
    snapshot = runtime.save_run()

    warnings = session._resume_warnings(snapshot)

    assert any("removed plan-mode subgraph" in warning for warning in warnings)


def test_tool_selection_cannot_filter_out_exit_plan_mode(tmp_path):
    # A ToolSelection that omits (or denies) exit_plan_mode must not strand an
    # entered plan mode without a model-usable exit: runtime assembly exempts
    # the tool from filtering at both listing and invoke.
    run = Run(id="run_selection", history=HistoryStore())
    base = build_first_party_provider(
        FirstPartyToolConfig(tool_mode="host", workspace=[str(tmp_path)], plan_state_provider=lambda: run.state.data)
    )
    for selection in (
        ToolSelection(allow_names=frozenset({"read_file", "find_files"})),
        ToolSelection(deny_names=frozenset({EXIT_PLAN_MODE_TOOL})),
    ):
        filtered = FilteredToolProvider(base, selection, exempt_names=frozenset({EXIT_PLAN_MODE_TOOL}))
        names = {definition.name for definition in filtered.list()}
        assert EXIT_PLAN_MODE_TOOL in names
        assert {schema.name for schema in planner_llm_tools(filtered)} >= {EXIT_PLAN_MODE_TOOL, "read_file"}

        executor = ToolExecutor(
            filtered,
            policy=build_default_tool_policy(),
            plan_state_provider=lambda: run.state,
        )
        activate_plan_mode(run.state, "task")
        decision = executor.evaluate_policy(_invocation(EXIT_PLAN_MODE_TOOL, {"plan": "Plan"}))
        assert decision.decision == PolicyDecision.REQUIRE_APPROVAL

        result = asyncio.run(filtered.invoke(EXIT_PLAN_MODE_TOOL, {"plan": "Plan v1"}))
        assert result.status == "ok"
        assert is_plan_active(run.state) is False


def test_bare_plan_exit_persists_across_reload(tmp_path):
    def make_runtime() -> AgentRuntimeV2:
        runtime = AgentRuntimeV2(
            llm_config={
                "provider": "chat_completions",
                "model_name": "test",
                "api_key": "not-needed",
                "base_url": "http://127.0.0.1/v1",
            },
            run_store_path=tmp_path / "runs",
            instructions=InstructionBundle(),
            autosave=True,
        )
        runtime.model_router = SingleModelRouter(PlanFlowLLM())
        runtime.executor = _plan_executor(runtime.run)
        return runtime

    runtime = make_runtime()
    session = AgentSession(runtime)
    runtime.begin_plan_turn("plan something")
    runtime.checkpoint_run(runtime.run)  # node-boundary autosave persisted active=True
    run_id = runtime.run.id

    result = session.exit_plan_mode()
    assert result.status == "ok"

    reloaded = make_runtime()
    reloaded.load_run(run_id)
    assert is_plan_active(reloaded.run.state) is False


# ── repl / session commands ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_bare_plan_command_toggles_plan_mode_off(tmp_path):
    runtime = _runtime(tmp_path)
    session = AgentSession(runtime)
    activate_plan_mode(runtime.run.state, "task")

    await _handle_command("/plan", session, _SilentReplUI())
    assert is_plan_active(runtime.run.state) is False

    # A second bare /plan is a harmless no-op.
    await _handle_command("/plan", session, _SilentReplUI())
    assert is_plan_active(runtime.run.state) is False


def test_session_status_reports_plan_mode(tmp_path):
    runtime = _runtime(tmp_path)
    session = AgentSession(runtime)
    assert session.status().plan_active is False
    activate_plan_mode(runtime.run.state, "task")
    assert session.status().plan_active is True
    assert session.plan_mode_active() is True
