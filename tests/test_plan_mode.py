from __future__ import annotations

import asyncio
import json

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
from austere.core.persistence.plan_file import PLAN_URI_PREFIX, PlanFileStore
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
    PLAN_MODE_ONLY_TOOLS,
    UPDATE_PLAN_TOOL,
    WRITE_PLAN_TOOL,
    PlanModeToolset,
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


def _plan_provider(data_provider, *, plan_files: PlanFileStore | None = None, run_id: str = "run_plan"):
    return build_plan_mode_provider(
        data_provider,
        plan_files=plan_files or PlanFileStore(None),
        current_run_id=lambda: run_id,
    )


def _plan_executor(
    run: Run,
    calls: list[str] | None = None,
    *,
    plan_files: PlanFileStore | None = None,
    policy: PolicySet | None = None,
    approval_callback=None,
    user_question_callback=None,
) -> ToolExecutor:
    provider = CompositeToolProvider(
        [
            _provider(calls),
            build_plan_mode_provider(
                lambda: run.state.data,
                plan_files=plan_files or PlanFileStore(None),
                current_run_id=lambda: run.id,
            ),
        ]
    )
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
    runtime.executor = _plan_executor(runtime.run, calls, plan_files=runtime.plan_file_store)
    return runtime


def _plan_text(version: int) -> str:
    if version == 1:
        return "Plan v1\n1. Read config\n2. Call API"
    return "Plan v2\n1. Read config\n2. Call API with retry"


def _tool_call_chunks(tool_id: str, name: str, arguments: dict, *, index: int = 0):
    return [
        StreamChunk(delta_type="tool_call", tool_index=index, tool_id=tool_id),
        StreamChunk(delta_type="tool_call", tool_index=index, tool_name=name),
        StreamChunk(delta_type="tool_call", tool_index=index, tool_args=json.dumps(arguments)),
    ]


class PlanFlowLLM:
    """Plan-mode aware fake: read → write_plan → exit_plan_mode() → execute.

    The plan document travels through the plan file, so a denied exit (with
    reviewer feedback in the transcript) triggers a rewrite before the next
    argumentless exit_plan_mode call."""

    def __init__(self):
        self.calls = []

    async def generate_stream(self, messages, tools=None, **kwargs):
        system = llm_text(messages[0])
        self.calls.append((system, messages, tools, kwargs))
        transcript = "\n".join(str(llm_text(message) or "") for message in messages)
        if PLAN_SYSTEM_MARKER in system:
            chunks = []
            if not any(message.role == "tool" for message in messages):
                chunks = _tool_call_chunks("read_1", "read_file", {"path": "config.toml"})
            elif f"wrote {PLAN_URI_PREFIX}" not in transcript:
                chunks = _tool_call_chunks("write_1", WRITE_PLAN_TOOL, {"content": _plan_text(1)})
            elif "add retry logic" in transcript and f"rewrote {PLAN_URI_PREFIX}" not in transcript:
                chunks = _tool_call_chunks("write_2", WRITE_PLAN_TOOL, {"content": _plan_text(2)})
            else:
                chunks = _tool_call_chunks("exit_1", EXIT_PLAN_MODE_TOOL, {})
            for chunk in chunks:
                yield chunk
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


# ── plan-mode tools ──────────────────────────────────────────────────────────


def test_exit_plan_mode_requires_active_plan_mode_and_plan_file():
    data: dict = {}
    plan_files = PlanFileStore(None)
    provider = _plan_provider(lambda: data, plan_files=plan_files, run_id="run_exit")

    inactive = asyncio.run(provider.invoke(EXIT_PLAN_MODE_TOOL, {}))
    assert inactive.status == "error"
    assert "Not in plan mode" in inactive.text
    assert inactive.stop_batch is True

    state = _StateData(data)
    activate_plan_mode(state, "task")
    missing = asyncio.run(provider.invoke(EXIT_PLAN_MODE_TOOL, {}))
    assert missing.status == "error"
    assert "write_plan" in missing.text
    assert missing.stop_batch is True
    assert is_plan_active(state) is True

    wrote = asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": "Plan\n1. Do it"}))
    assert wrote.status == "ok"
    # A legacy-shaped call still passing `plan` is tolerated (ignored), never a
    # TypeError: an invoker-synthesized error would not carry stop_batch.
    ok = asyncio.run(provider.invoke(EXIT_PLAN_MODE_TOOL, {"plan": "ignored"}))
    assert ok.status == "ok"
    assert "approved" in ok.text
    assert f"{PLAN_URI_PREFIX}plan-1.md" in ok.text
    assert ok.stop_batch is True
    assert is_plan_active(state) is False
    assert plan_files.read_text("run_exit", "plan-1.md") == "Plan\n1. Do it"


def test_reentered_plan_mode_cannot_submit_previous_plan():
    # The session pointer, not file existence, gates submission: a second
    # planning session must not be able to submit (or even preview) the first
    # session's approved plan without drafting its own file.
    data: dict = {}
    plan_files = PlanFileStore(None)
    provider = _plan_provider(lambda: data, plan_files=plan_files, run_id="run_reenter")
    toolset = PlanModeToolset(
        lambda: data, plan_files=plan_files, current_run_id=lambda: "run_reenter"
    )
    state = _StateData(data)

    activate_plan_mode(state, "first task")
    asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": "old plan", "name": "plan-first.md"}))
    approved = asyncio.run(provider.invoke(EXIT_PLAN_MODE_TOOL, {}))
    assert approved.status == "ok"

    activate_plan_mode(state, "second task")
    stale = asyncio.run(provider.invoke(EXIT_PLAN_MODE_TOOL, {}))
    assert stale.status == "error"
    assert "this planning session" in stale.text
    assert stale.stop_batch is True
    assert is_plan_active(state) is True
    # Approval happens before the tool runs, so the panel preview must warn
    # instead of rendering the previous session's plan as if up for review.
    preview = toolset.preview_exit_plan_mode()
    assert preview.kind == "error"
    # update_plan is equally session-bound.
    blocked = asyncio.run(provider.invoke(UPDATE_PLAN_TOOL, {"old_string": "old", "new_string": "new"}))
    assert blocked.status == "error"

    asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": "new plan", "name": "plan-second.md"}))
    ok = asyncio.run(provider.invoke(EXIT_PLAN_MODE_TOOL, {}))
    assert ok.status == "ok"
    assert f"{PLAN_URI_PREFIX}plan-second.md" in ok.text
    # Using a different name leaves the first session's plan untouched.
    assert plan_files.read_text("run_reenter", "plan-first.md") == "old plan"
    assert plan_files.read_text("run_reenter", "plan-second.md") == "new plan"


def test_new_session_may_explicitly_rewrite_existing_named_plan():
    # Rewriting an existing name is a supported flow, not a bypass: the
    # pointer only blocks submitting content the current session never wrote.
    # This pins the overwrite semantics so a future maintainer doesn't
    # mistake them for a stale-plan hole.
    data: dict = {}
    plan_files = PlanFileStore(None)
    provider = _plan_provider(lambda: data, plan_files=plan_files, run_id="run_rewrite")
    state = _StateData(data)

    activate_plan_mode(state, "first task")
    asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": "old", "name": "plan-auth.md"}))
    assert asyncio.run(provider.invoke(EXIT_PLAN_MODE_TOOL, {})).status == "ok"

    activate_plan_mode(state, "second task")
    # Before this session writes, the existing file is not submittable.
    assert asyncio.run(provider.invoke(EXIT_PLAN_MODE_TOOL, {})).status == "error"

    rewrote = asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": "new", "name": "plan-auth.md"}))
    assert rewrote.status == "ok"
    assert f"rewrote {PLAN_URI_PREFIX}plan-auth.md" in rewrote.text
    assert plan_files.read_text("run_rewrite", "plan-auth.md") == "new"

    ok = asyncio.run(provider.invoke(EXIT_PLAN_MODE_TOOL, {}))
    assert ok.status == "ok"
    assert f"{PLAN_URI_PREFIX}plan-auth.md" in ok.text
    assert is_plan_active(state) is False


def test_exit_plan_mode_result_carries_plan_and_task_bridge():
    data: dict = {}
    plan_files = PlanFileStore(None)
    provider = _plan_provider(lambda: data, plan_files=plan_files, run_id="run_approved")
    state = _StateData(data)

    activate_plan_mode(state, "task")
    content = "# Plan\n1. Read config\n2. Call API\n"
    asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": content, "name": "plan-fix.md"}))
    ok = asyncio.run(provider.invoke(EXIT_PLAN_MODE_TOOL, {}))
    assert ok.status == "ok"
    assert is_plan_active(state) is False
    # The ok result carries the approved plan document on display_metadata
    # (the UI-only display channel, never projected to the LLM; display_diff
    # stays diff-only and provider_metadata stays provider protocol data) so
    # the TUI can show what was approved on the unreviewed auto path, and
    # nudges the model to bridge into the task tools — conditionally, since
    # tool_selection may have filtered them out (not filtering-exempt).
    assert ok.display_diff == ""
    assert ok.provider_metadata == {}
    assert ok.display_metadata["plan_document"] == content
    assert "If the task tools are available" in ok.text
    assert "task_create" in ok.text


def test_write_plan_creates_and_rewrites_with_display_diff():
    data: dict = {}
    plan_files = PlanFileStore(None)
    provider = _plan_provider(lambda: data, plan_files=plan_files, run_id="run_write")
    state = _StateData(data)

    inactive = asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": "Plan"}))
    assert inactive.status == "error"
    assert "only available while in plan mode" in inactive.text

    activate_plan_mode(state, "task")
    empty = asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": "   "}))
    assert empty.status == "error"

    invalid = asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": "Plan", "name": "a/b.md"}))
    assert invalid.status == "error"

    # First unnamed write auto-names the session file (plan-<n>.md).
    first = asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": "Plan v1\n1. Read config\n"}))
    assert first.status == "ok"
    assert f"wrote {PLAN_URI_PREFIX}plan-1.md" in first.text
    # Not a review gate: drafting never stops the batch.
    assert first.stop_batch is False
    assert "+Plan v1" in first.display_diff
    assert plan_files.read_text("run_write", "plan-1.md") == "Plan v1\n1. Read config\n"

    # A later unnamed write keeps revising this session's pointer file.
    second = asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": "Plan v2\n1. Retry\n"}))
    assert second.status == "ok"
    assert f"rewrote {PLAN_URI_PREFIX}plan-1.md" in second.text
    assert "-Plan v1" in second.display_diff
    assert "+Plan v2" in second.display_diff
    assert plan_files.read_text("run_write", "plan-1.md") == "Plan v2\n1. Retry\n"

    # An explicit name (".md" appended) redirects the session pointer.
    named = asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": "Named plan\n", "name": "plan-fix-auth"}))
    assert named.status == "ok"
    assert f"wrote {PLAN_URI_PREFIX}plan-fix-auth.md" in named.text
    assert plan_files.read_text("run_write", "plan-fix-auth.md") == "Named plan\n"
    assert plan_files.list_names("run_write") == ["plan-1.md", "plan-fix-auth.md"]


def test_update_plan_mirrors_update_file_semantics():
    data: dict = {}
    plan_files = PlanFileStore(None)
    provider = _plan_provider(lambda: data, plan_files=plan_files, run_id="run_update")
    state = _StateData(data)

    inactive = asyncio.run(provider.invoke(UPDATE_PLAN_TOOL, {"old_string": "a", "new_string": "b"}))
    assert inactive.status == "error"
    assert "only available while in plan mode" in inactive.text

    activate_plan_mode(state, "task")
    no_file = asyncio.run(provider.invoke(UPDATE_PLAN_TOOL, {"old_string": "a", "new_string": "b"}))
    assert no_file.status == "error"
    assert "write_plan" in no_file.text

    asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": "Step A\nStep B\nStep A\n"}))

    identical = asyncio.run(provider.invoke(UPDATE_PLAN_TOOL, {"old_string": "x", "new_string": "x"}))
    assert identical.status == "error"

    miss = asyncio.run(provider.invoke(UPDATE_PLAN_TOOL, {"old_string": "Step C", "new_string": "X"}))
    assert miss.status == "error"
    assert "not found" in miss.text

    multi = asyncio.run(provider.invoke(UPDATE_PLAN_TOOL, {"old_string": "Step A", "new_string": "Step Z"}))
    assert multi.status == "error"
    assert "matches 2 locations" in multi.text

    replaced_all = asyncio.run(
        provider.invoke(
            UPDATE_PLAN_TOOL,
            {"old_string": "Step A", "new_string": "Step Z", "replace_all": True},
        )
    )
    assert replaced_all.status == "ok"
    assert "2 replacements" in replaced_all.text
    assert replaced_all.stop_batch is False
    assert plan_files.read_text("run_update", "plan-1.md") == "Step Z\nStep B\nStep Z\n"

    single = asyncio.run(provider.invoke(UPDATE_PLAN_TOOL, {"old_string": "Step B", "new_string": "Step Y"}))
    assert single.status == "ok"
    assert "1 replacement" in single.text
    assert "-Step B" in single.display_diff
    assert "+Step Y" in single.display_diff


class _StateData:
    __slots__ = ("data",)

    def __init__(self, data: dict):
        self.data = data


def test_enter_plan_mode_activates_flag_and_denies_reentry():
    data: dict = {}
    provider = _plan_provider(lambda: data)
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
    provider = _plan_provider(dict)
    result = asyncio.run(provider.invoke(ENTER_PLAN_MODE_TOOL, {"task": "   "}))
    assert result.status == "error"
    assert result.stop_batch is True


def test_enter_plan_mode_limited_to_once_per_turn_and_reset_by_begin_turn(tmp_path):
    runtime = _runtime(tmp_path)
    data = runtime.run.state.data
    provider = _plan_provider(lambda: data)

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


def _first_party_plan_config(tmp_path, **overrides) -> FirstPartyToolConfig:
    settings = {
        "tool_mode": "host",
        "workspace": [str(tmp_path)],
        "plan_state_provider": dict,
        "plan_file_store": PlanFileStore(None),
        "current_run_id": lambda: "run_assembly",
    }
    settings.update(overrides)
    return FirstPartyToolConfig(**settings)


def test_first_party_assembly_registers_exit_always_and_enter_by_flag(tmp_path):
    without_state = build_first_party_provider(FirstPartyToolConfig(tool_mode="host", workspace=[str(tmp_path)]))
    names = {definition.name for definition in without_state.list()}
    assert ENTER_PLAN_MODE_TOOL not in names
    assert names.isdisjoint(PLAN_MODE_ONLY_TOOLS)

    with_enter = build_first_party_provider(_first_party_plan_config(tmp_path))
    names = {definition.name for definition in with_enter.list()}
    assert ENTER_PLAN_MODE_TOOL in names
    assert names >= PLAN_MODE_ONLY_TOOLS

    no_enter = build_first_party_provider(_first_party_plan_config(tmp_path, enter_plan_mode_enabled=False))
    names = {definition.name for definition in no_enter.list()}
    assert ENTER_PLAN_MODE_TOOL not in names
    # The drafting surface and the exit are always registered with plan mode:
    # a mode the user can enter must be draftable and exitable.
    assert names >= PLAN_MODE_ONLY_TOOLS


def test_first_party_assembly_requires_plan_file_store_with_plan_state(tmp_path):
    with pytest.raises(ValueError, match="plan_file_store"):
        build_first_party_provider(
            FirstPartyToolConfig(tool_mode="host", workspace=[str(tmp_path)], plan_state_provider=dict)
        )
    with pytest.raises(ValueError, match="current_run_id"):
        build_first_party_provider(
            _first_party_plan_config(tmp_path, current_run_id=None)
        )


# ── policy ───────────────────────────────────────────────────────────────────


def _invocation(name: str, arguments: dict | None = None) -> ToolInvocation:
    return ToolInvocation(tool_name=name, arguments=arguments or {}, run_id="run", node_id="tools")


def test_default_policy_requires_review_for_exit_plan_mode():
    policy = build_default_tool_policy()
    result = policy.decide(_invocation(EXIT_PLAN_MODE_TOOL))
    assert result.decision == PolicyDecision.REQUIRE_APPROVAL
    assert result.rule_name == "plan_exit_requires_review"

    # SAFE risk: manual and auto_edits prompt the human; auto auto-approves.
    invocation = _invocation(EXIT_PLAN_MODE_TOOL)
    assert policy.should_auto_approve(invocation) is False
    policy.approval_mode = ApprovalMode.AUTO_EDITS
    assert policy.should_auto_approve(invocation) is False
    policy.approval_mode = ApprovalMode.AUTO
    assert policy.should_auto_approve(invocation) is True


def test_exit_plan_mode_rule_survives_bash_prefix_policy_rebuild(tmp_path):
    policy = build_default_tool_policy()
    store = BashApprovalPrefixStore(tmp_path)
    store.add("git status *")
    store.install_into_policy(policy)

    result = policy.decide(_invocation(EXIT_PLAN_MODE_TOOL))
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

    # The drafting tools are SAFE and planner-listable: no approval friction.
    draft = executor.evaluate_policy(_invocation(WRITE_PLAN_TOOL, {"content": "p"}))
    assert draft.decision == PolicyDecision.ALLOW
    revise = executor.evaluate_policy(_invocation(UPDATE_PLAN_TOOL, {"old_string": "a", "new_string": "b"}))
    assert revise.decision == PolicyDecision.ALLOW

    exit_result = executor.evaluate_policy(_invocation(EXIT_PLAN_MODE_TOOL))
    assert exit_result.decision == PolicyDecision.REQUIRE_APPROVAL


def test_executor_denies_plan_only_tools_when_inactive():
    run = Run(id="run_inactive", history=HistoryStore())
    executor = _plan_executor(run)

    for name in sorted(PLAN_MODE_ONLY_TOOLS):
        result = executor.evaluate_policy(_invocation(name))
        assert result.decision == PolicyDecision.DENY
        assert result.rule_name == "plan_tools_require_plan_mode"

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
        [
            build_filesystem_provider(mode="host", workspace=[str(ws)]),
            _plan_provider(lambda: run.state.data, run_id=run.id),
        ]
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


def test_executor_plan_mode_blocks_out_of_scope_git_reads(tmp_path):
    from austere.core.tools.implementations.git import build_git_provider

    ws = tmp_path / "ws"
    outside = tmp_path / "outside_repo"
    ws.mkdir()
    outside.mkdir()

    run = Run(id="run_git_scope", history=HistoryStore())
    provider = CompositeToolProvider(
        [
            build_git_provider(workspace=[str(ws)]),
            _plan_provider(lambda: run.state.data, run_id=run.id),
        ]
    )
    executor = ToolExecutor(
        provider,
        policy=build_default_tool_policy(),
        plan_state_provider=lambda: run.state,
    )
    activate_plan_mode(run.state, "task")

    in_scope = executor.evaluate_policy(_invocation("git_status", {}))
    assert in_scope.decision == PolicyDecision.ALLOW

    out_of_scope = executor.evaluate_policy(_invocation("git_show", {"repo_path": str(outside), "ref": "HEAD"}))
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
        CompositeToolProvider([provider, _plan_provider(lambda: run.state.data, run_id=run.id)]),
        policy=build_default_tool_policy(),
        plan_state_provider=lambda: run.state,
    )
    activate_plan_mode(run.state, "task")

    result = executor.evaluate_policy(_invocation("flaky_read"))
    assert result.decision == PolicyDecision.DENY


def test_planner_llm_tools_projection(tmp_path):
    provider = build_first_party_provider(_first_party_plan_config(tmp_path, task_state_provider=dict))
    names = {schema.name for schema in planner_llm_tools(provider)}
    assert names >= PLAN_MODE_ONLY_TOOLS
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
            _plan_provider(lambda: run.state.data, run_id=run.id),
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
    assert react_tools.isdisjoint(PLAN_MODE_ONLY_TOOLS)
    assert "write_file" in react_tools

    activate_plan_mode(runtime.run.state, "plan it")
    plan_window = await llm_context.build(runtime.history, node_id="llm", run_id=runtime.run.id)
    plan_system = llm_text(plan_window.llm_messages[0])
    plan_tools = {schema.name for schema in plan_window.llm_tools or []}
    assert PLAN_SYSTEM_MARKER in plan_system
    assert plan_tools >= PLAN_MODE_ONLY_TOOLS
    assert ENTER_PLAN_MODE_TOOL not in plan_tools
    assert "write_file" not in plan_tools

    # gate and llm share the same switcher instance.
    gate_window = await llm_context.build(runtime.history, node_id="gate", run_id=runtime.run.id)
    assert {schema.name for schema in gate_window.llm_tools or []} == plan_tools

    deactivate_plan_mode(runtime.run.state)
    back = await llm_context.build(runtime.history, node_id="llm", run_id=runtime.run.id)
    assert {schema.name for schema in back.llm_tools or []}.isdisjoint(PLAN_MODE_ONLY_TOOLS)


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
    last = list(runtime.history.items())[-1]
    assert last.metadata.plan_internal is False
    assert last.metadata.node_id == ""
    assert llm_text(last.content) == "draft a migration plan"


class BatchedEnterLLM:
    """Batches enter_plan_mode with a trailing side-effect call."""

    async def generate_stream(self, messages, tools=None, **kwargs):
        system = llm_text(messages[0])
        tool_names = {schema.name for schema in tools or []}
        transcript = "\n".join(str(llm_text(message) or "") for message in messages)
        if PLAN_SYSTEM_MARKER in system:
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
        system = llm_text(messages[0])
        transcript = "\n".join(str(llm_text(message) or "") for message in messages)
        if PLAN_SYSTEM_MARKER in system:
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
        transcript = "\n".join(str(llm_text(message) or "") for message in messages)
        if PLAN_SYSTEM_MARKER in system:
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


def test_tool_selection_cannot_filter_out_plan_mode_only_tools(tmp_path):
    # A ToolSelection that omits (or denies) the plan-mode-only tools must not
    # strand an entered plan mode without a drafting surface or a model-usable
    # exit: runtime assembly exempts them from filtering at listing and invoke.
    run = Run(id="run_selection", history=HistoryStore())
    base = build_first_party_provider(
        _first_party_plan_config(
            tmp_path,
            plan_state_provider=lambda: run.state.data,
            current_run_id=lambda: run.id,
        )
    )
    for selection in (
        ToolSelection(allow_names=frozenset({"read_file", "find_files"})),
        ToolSelection(deny_names=frozenset(PLAN_MODE_ONLY_TOOLS)),
    ):
        filtered = FilteredToolProvider(base, selection, exempt_names=PLAN_MODE_ONLY_TOOLS)
        names = {definition.name for definition in filtered.list()}
        assert names >= PLAN_MODE_ONLY_TOOLS
        assert {schema.name for schema in planner_llm_tools(filtered)} >= PLAN_MODE_ONLY_TOOLS | {"read_file"}

        executor = ToolExecutor(
            filtered,
            policy=build_default_tool_policy(),
            plan_state_provider=lambda: run.state,
        )
        activate_plan_mode(run.state, "task")
        decision = executor.evaluate_policy(_invocation(EXIT_PLAN_MODE_TOOL))
        assert decision.decision == PolicyDecision.REQUIRE_APPROVAL

        wrote = asyncio.run(filtered.invoke(WRITE_PLAN_TOOL, {"content": "Plan v1"}))
        assert wrote.status == "ok"
        result = asyncio.run(filtered.invoke(EXIT_PLAN_MODE_TOOL, {}))
        assert result.status == "ok"
        assert is_plan_active(run.state) is False


def test_plan_flow_works_with_memory_run_store(tmp_path):
    # An in-memory run store keeps run data off disk; the plan draft lands in
    # a lazily created temp root instead, so the flow is identical.
    from austere.app.factory import InMemoryRunStore

    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store=InMemoryRunStore(),
        instructions=InstructionBundle(),
    )
    provider = _plan_provider(
        lambda: runtime.run.state.data,
        plan_files=runtime.plan_file_store,
        run_id=runtime.run.id,
    )
    activate_plan_mode(runtime.run.state, "task")

    wrote = asyncio.run(provider.invoke(WRITE_PLAN_TOOL, {"content": "Plan v1"}))
    assert wrote.status == "ok"
    assert runtime.plan_file_store.read_text(runtime.run.id, "plan-1.md") == "Plan v1"
    ok = asyncio.run(provider.invoke(EXIT_PLAN_MODE_TOOL, {}))
    assert ok.status == "ok"
    assert is_plan_active(runtime.run.state) is False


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
        runtime.executor = _plan_executor(runtime.run, plan_files=runtime.plan_file_store)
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
