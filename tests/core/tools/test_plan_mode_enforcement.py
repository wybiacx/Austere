from __future__ import annotations

import asyncio
import os

import pytest

from austere.core.context.history_store import HistoryStore
from austere.core.runtime.plan import (
    activate_plan_mode,
    deactivate_plan_mode,
    is_plan_active,
)
from austere.core.runtime.run import Run
from austere.core.tools.assembly.first_party import build_first_party_provider
from austere.core.tools.contracts.approval import ToolApprovalResult
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.policy import (
    ApprovalMode,
    PolicyDecision,
    PolicyRule,
    build_default_tool_policy,
)
from austere.core.tools.implementations.plan_mode import (
    ENTER_PLAN_MODE_TOOL,
    EXIT_PLAN_MODE_TOOL,
    PLAN_MODE_ONLY_TOOLS,
    UPDATE_PLAN_TOOL,
    WRITE_PLAN_TOOL,
)
from austere.core.tools.implementations.shell.bash_prefix_approval import BashApprovalPrefixStore
from austere.core.tools.implementations.tasks import TASK_TOOL_NAMES, build_tasks_provider
from austere.core.tools.implementations.user_question import (
    ASK_USER_QUESTION_TOOL,
)
from austere.core.tools.providers import FilteredToolProvider, ToolSelection
from austere.core.tools.providers.composite import CompositeToolProvider
from tests.helpers.plan_mode import (
    _first_party_plan_config,
    _plan_executor,
    _plan_provider,
)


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


def test_review_plans_in_auto_keeps_only_exit_plan_mode_for_review(tmp_path):
    policy = build_default_tool_policy()
    policy.approval_mode = ApprovalMode.AUTO
    policy.review_plans_in_auto = True
    store = BashApprovalPrefixStore(tmp_path)
    store.add("git status *")
    store.install_into_policy(policy)

    assert policy.should_auto_approve(_invocation(EXIT_PLAN_MODE_TOOL)) is False
    assert policy.should_auto_approve(_invocation("write_file")) is True


def test_exit_plan_mode_rule_survives_bash_prefix_policy_rebuild(tmp_path):
    policy = build_default_tool_policy()
    store = BashApprovalPrefixStore(tmp_path)
    store.add("git status *")
    store.install_into_policy(policy)

    result = policy.decide(_invocation(EXIT_PLAN_MODE_TOOL))
    assert result.decision == PolicyDecision.REQUIRE_APPROVAL
    assert result.rule_name == "plan_exit_requires_review"


def test_executor_plan_mode_preserves_default_tool_policy():
    run = Run(id="run_enforce", history=HistoryStore())
    executor = _plan_executor(run)
    activate_plan_mode(run.state, "task")

    write = executor.evaluate_policy(_invocation("write_file", {"path": "x"}))
    assert write.decision == PolicyDecision.REQUIRE_APPROVAL
    assert write.rule_name == "manual_approval_for_risky_tools"

    network = executor.evaluate_policy(_invocation("web_search", {"query": "q"}))
    assert network.decision == PolicyDecision.REQUIRE_APPROVAL

    output = executor.evaluate_policy(_invocation("bash_output", {"task_id": "t"}))
    assert output.decision == PolicyDecision.ALLOW

    read = executor.evaluate_policy(_invocation("read_file", {"path": "x"}))
    assert read.decision == PolicyDecision.ALLOW

    question = executor.evaluate_policy(_invocation(ASK_USER_QUESTION_TOOL, {"questions": []}))
    assert question.decision == PolicyDecision.ALLOW

    # Drafting stays approval-free; submitting the plan still requires review.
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


def test_executor_plan_mode_keeps_out_of_scope_read_approval(tmp_path):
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
    assert out_of_scope.decision == PolicyDecision.REQUIRE_APPROVAL
    assert out_of_scope.rule_name == "manual_approval_for_risky_tools"


def test_executor_plan_mode_keeps_out_of_scope_git_approval(tmp_path):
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
    assert out_of_scope.decision == PolicyDecision.REQUIRE_APPROVAL
    assert out_of_scope.rule_name == "manual_approval_for_risky_tools"


@pytest.mark.parametrize("approval_mode", list(ApprovalMode))
def test_executor_plan_mode_preserves_custom_policy_denials(approval_mode):
    run = Run(id="run_deny", history=HistoryStore())
    policy = build_default_tool_policy()
    policy.approval_mode = approval_mode
    policy.rules.insert(
        0, PolicyRule(decision=PolicyDecision.DENY, tool_names=frozenset({"write_file"}), name="deny_write")
    )
    calls: list[str] = []
    executor = _plan_executor(run, calls, policy=policy)
    activate_plan_mode(run.state, "task")

    outcome = asyncio.run(executor.execute(_invocation("write_file", {"path": "experiment.txt"})))
    assert outcome.result.status == "denied"
    assert outcome.policy.rule_name == "deny_write"
    assert calls == []


@pytest.mark.parametrize("approved", [False, True])
def test_plan_mode_writes_follow_the_ordinary_approval_callback(approved):
    run = Run(id="run_approve", history=HistoryStore())
    calls: list[str] = []
    approvals: list[str] = []

    async def approve(invocation):
        approvals.append(invocation.tool_name)
        return ToolApprovalResult(approved=approved)

    executor = _plan_executor(run, calls, approval_callback=approve)
    activate_plan_mode(run.state, "investigate")
    outcome = asyncio.run(executor.execute(_invocation("write_file", {"path": "experiment.txt"})))
    assert approvals == ["write_file"]
    assert outcome.result.status == ("ok" if approved else "denied")
    assert calls == (["write:experiment.txt"] if approved else [])
    assert is_plan_active(run.state)


def test_executor_tool_schemas_stay_constant_across_plan_transitions(tmp_path):
    run = Run(id="run_schemas", history=HistoryStore())
    provider = build_first_party_provider(
        _first_party_plan_config(tmp_path, plan_state_provider=lambda: run.state.data, task_state_provider=dict)
    )
    executor = ToolExecutor(provider, plan_state_provider=lambda: run.state)
    original = executor.llm_tools()
    activate_plan_mode(run.state, "task")
    assert executor.llm_tools() == original
    deactivate_plan_mode(run.state)
    assert executor.llm_tools() == original
    names = {schema.name for schema in original}
    assert names >= PLAN_MODE_ONLY_TOOLS | set(TASK_TOOL_NAMES)
    assert {ENTER_PLAN_MODE_TOOL, "read_file", "write_file", "web_search"} <= names
    shell = "shell" if os.name == "nt" else "bash"
    assert {shell, f"{shell}_output", f"{shell}_kill"} <= names


def test_executor_plan_mode_allows_task_tracking():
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
        assert result.decision == PolicyDecision.ALLOW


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
