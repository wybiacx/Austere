from __future__ import annotations

import asyncio

from austere.core.context.history_store import HistoryStore
from austere.core.runtime.plan import (
    activate_plan_mode,
    is_plan_active,
)
from austere.core.runtime.run import Run
from austere.core.tools.assembly.first_party import build_first_party_provider
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.provider import RiskLevel
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.planning_scope import planner_llm_tools
from austere.core.tools.flow.policy import (
    ApprovalMode,
    PolicyDecision,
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
from austere.core.tools.providers.local import LocalToolProvider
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


def test_exit_plan_mode_rule_survives_bash_prefix_policy_rebuild(tmp_path):
    policy = build_default_tool_policy()
    store = BashApprovalPrefixStore(tmp_path)
    store.add("git status *")
    store.install_into_policy(policy)

    result = policy.decide(_invocation(EXIT_PLAN_MODE_TOOL))
    assert result.decision == PolicyDecision.REQUIRE_APPROVAL
    assert result.rule_name == "plan_exit_requires_review"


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
