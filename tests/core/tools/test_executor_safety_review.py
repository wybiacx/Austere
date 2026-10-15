"""ToolExecutor 的 LLM 安全审查流测试。

auto_edits 是唯一审查档，按命令是否实际被 OS 沙盒围栏选 host/sandbox profile；
manual 把走到 REQUIRE_APPROVAL 的命令原样交给人（用户自己记忆的 bash 前缀是有意
保留的例外，它在策略层就 ALLOW，跨档位生效），auto 一切 REQUIRE_APPROVAL 已自动
放行——两者都不调用审查模型。
"""

from __future__ import annotations

import os
from dataclasses import replace

import pytest

from austere.core.tools.contracts.approval import ToolApprovalResult
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.provider import RiskLevel, ToolCategory
from austere.core.tools.contracts.safety import SafetyReviewResult, SafetyVerdict
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.outcome import ToolAuditKind
from austere.core.tools.flow.policy import (
    ApprovalMode,
    PolicyDecision,
    PolicyRule,
    approval_mode_label,
    build_default_tool_policy,
    next_approval_mode,
)
from austere.core.tools.flow.policy.set import APPROVAL_MODE_CYCLE
from austere.core.tools.flow.safety_review import (
    LLM_SAFETY_REVIEW_SAFE_REASON,
    SafetyReviewProfile,
)
from austere.core.tools.providers.local import LocalToolProvider


class _StubReviewer:
    def __init__(self, result: SafetyReviewResult):
        self.result = result
        self.reviewed: list[ToolInvocation] = []
        self.profiles: list[SafetyReviewProfile] = []

    async def review(
        self,
        invocation: ToolInvocation,
        *,
        profile: SafetyReviewProfile = SafetyReviewProfile.HOST,
    ) -> SafetyReviewResult:
        self.reviewed.append(invocation)
        self.profiles.append(profile)
        return self.result


class _RecordingJournal:
    def __init__(self):
        self.approval_decided: list[ToolApprovalResult] = []
        self.approval_required: list[str] = []

    def record_planned(self, record) -> None:  # pragma: no cover - unused
        pass

    def record_policy_decided(self, invocation_id, policy) -> None:
        pass

    def record_approval_required(self, invocation_id) -> None:
        self.approval_required.append(invocation_id)

    def record_approval_decided(self, invocation_id, approval) -> None:
        self.approval_decided.append(approval)

    def record_started(self, invocation_id) -> None:
        pass

    def record_finished(self, invocation_id, result, *, continue_batch=None, continue_graph=None) -> None:
        pass


def _safe_result() -> SafetyReviewResult:
    return SafetyReviewResult(verdict=SafetyVerdict.SAFE, reason="read-only", model="stub")


def _uncertain_result() -> SafetyReviewResult:
    return SafetyReviewResult(verdict=SafetyVerdict.UNCERTAIN, reason="not sure", model="stub")


def _dangerous_result() -> SafetyReviewResult:
    return SafetyReviewResult(verdict=SafetyVerdict.DANGEROUS, reason="wipes disk", model="stub")


def _unavailable_result() -> SafetyReviewResult:
    return SafetyReviewResult(verdict=None, unavailable=True, unavailable_reason="timeout")


def _provider() -> LocalToolProvider:
    provider = LocalToolProvider()
    provider.register(
        "bash",
        "Run a command.",
        {"type": "object", "properties": {"command": {"type": "string"}}},
        lambda command="", **kwargs: f"ran: {command}",
        risk=RiskLevel.RUNS_CODE,
        category=ToolCategory.EXECUTION,
    )
    provider.register(
        "bash_kill",
        "Kill a background task.",
        {"type": "object", "properties": {"task_id": {"type": "string"}}},
        lambda task_id="": f"killed: {task_id}",
        risk=RiskLevel.RUNS_CODE,
        category=ToolCategory.EXECUTION,
    )
    provider.register(
        "write_file",
        "Write a file.",
        {"type": "object", "properties": {}},
        lambda **kwargs: "written",
        risk=RiskLevel.WRITES_FS,
    )
    return provider


def _executor(reviewer, *, approval_callback=None, journal=None, policy=None) -> ToolExecutor:
    policy = policy or build_default_tool_policy()
    policy.approval_mode = ApprovalMode.AUTO_EDITS
    return ToolExecutor(
        _provider(),
        policy=policy,
        approval_callback=approval_callback,
        journal=journal,
        safety_reviewer=reviewer,
    )


def _bash_invocation(command: str = "git status && ls") -> ToolInvocation:
    return ToolInvocation(
        tool_name="bash",
        arguments={"command": command, "explanation": "check"},
        run_id="run-1",
        node_id="tools",
    )


@pytest.mark.asyncio
async def test_safe_verdict_auto_approves_without_approval_callback():
    reviewer = _StubReviewer(_safe_result())
    journal = _RecordingJournal()
    callback_calls = []

    async def _approval(invocation):
        callback_calls.append(invocation)
        return ToolApprovalResult(approved=True, continue_batch=True, continue_graph=True)

    executor = _executor(reviewer, approval_callback=_approval, journal=journal)
    outcome = await executor.execute(_bash_invocation(), invocation_id="inv-1")

    assert outcome.result.status == "ok"
    assert callback_calls == []
    assert len(reviewer.reviewed) == 1
    assert journal.approval_required == []
    assert len(journal.approval_decided) == 1
    assert journal.approval_decided[0].approved is True
    assert journal.approval_decided[0].reason == LLM_SAFETY_REVIEW_SAFE_REASON
    kinds = [event.kind for event in outcome.events]
    assert ToolAuditKind.SAFETY_REVIEWED in kinds
    assert ToolAuditKind.APPROVAL_REQUIRED not in kinds
    policy_event = next(event for event in outcome.events if event.kind == ToolAuditKind.POLICY_DECIDED)
    # 事件先于审查发出,但必须如实声明"接下来是安全审查"而不是承诺人工审批。
    assert policy_event.payload["pending_safety_review"] is True
    assert policy_event.payload["auto_approved"] is False


def _first_party_bash_provider() -> LocalToolProvider:
    provider = LocalToolProvider(provider_name="first_party")
    provider.register(
        "bash",
        "Run a command.",
        {"type": "object", "properties": {"command": {"type": "string"}}},
        lambda command="", **kwargs: f"ran: {command}",
        risk=RiskLevel.RUNS_CODE,
        category=ToolCategory.EXECUTION,
    )
    return provider


@pytest.mark.asyncio
async def test_sandboxed_first_party_bash_selects_sandbox_profile():
    reviewer = _StubReviewer(_safe_result())
    policy = build_default_tool_policy()
    policy.approval_mode = ApprovalMode.AUTO_EDITS
    executor = ToolExecutor(
        _first_party_bash_provider(),
        policy=policy,
        safety_reviewer=reviewer,
        execution_sandboxed=True,
    )

    await executor.execute(_bash_invocation(), invocation_id="inv-1")

    assert reviewer.profiles == [SafetyReviewProfile.SANDBOX]


@pytest.mark.asyncio
async def test_non_first_party_execution_never_gets_sandbox_profile():
    # Mode-confusion guard: even with execution_sandboxed=True, a non-first-party
    # EXECUTION tool (e.g. an MCP-shaped command) is not physically confined and
    # must be reviewed with the strict host profile.
    reviewer = _StubReviewer(_safe_result())
    policy = build_default_tool_policy()
    policy.approval_mode = ApprovalMode.AUTO_EDITS
    executor = ToolExecutor(
        _provider(),  # provider_name="local"
        policy=policy,
        safety_reviewer=reviewer,
        execution_sandboxed=True,
    )

    await executor.execute(_bash_invocation(), invocation_id="inv-1")

    assert reviewer.profiles == [SafetyReviewProfile.HOST]


@pytest.mark.asyncio
async def test_manual_mode_never_reviews():
    # manual 的关键语义：即使配了审查模型、命令又跑在 OS 沙盒里，也不得调用
    # 审查模型——走到 REQUIRE_APPROVAL 的命令必须原样送到人面前。
    reviewer = _StubReviewer(_safe_result())
    policy = build_default_tool_policy()
    policy.approval_mode = ApprovalMode.MANUAL
    approvals: list[ToolInvocation] = []

    async def _approval(invocation):
        approvals.append(invocation)
        return ToolApprovalResult(approved=True, continue_batch=True, continue_graph=True)

    executor = ToolExecutor(
        _first_party_bash_provider(),
        policy=policy,
        approval_callback=_approval,
        safety_reviewer=reviewer,
        execution_sandboxed=True,
    )

    await executor.execute(_bash_invocation(), invocation_id="inv-1")

    assert reviewer.reviewed == []
    assert len(approvals) == 1
    # 面板拿到的 invocation 上不该挂任何 verdict。
    assert approvals[0].safety_review is None


@pytest.mark.asyncio
async def test_sandbox_escape_command_skips_review_and_goes_manual():
    # A deliberate escape (sandbox=false) must never be LLM-safe-auto'd: no
    # review runs and it falls through to manual approval, even when the session
    # is otherwise sandboxed.
    reviewer = _StubReviewer(_safe_result())
    policy = build_default_tool_policy()
    policy.approval_mode = ApprovalMode.AUTO_EDITS
    approvals: list[ToolInvocation] = []

    async def _approval(invocation):
        approvals.append(invocation)
        return ToolApprovalResult(approved=True, continue_batch=True, continue_graph=True)

    executor = ToolExecutor(
        _first_party_bash_provider(),
        policy=policy,
        approval_callback=_approval,
        safety_reviewer=reviewer,
        execution_sandboxed=True,
    )
    invocation = ToolInvocation(
        tool_name="bash",
        arguments={"command": "echo hi", "explanation": "x", "sandbox": False},
        run_id="run-1",
        node_id="tools",
    )

    await executor.execute(invocation, invocation_id="inv-1")

    assert reviewer.reviewed == []
    assert len(approvals) == 1


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="sandbox argument is POSIX-only")
@pytest.mark.parametrize("sandbox", [None, 0, 1, "", [], {}])
async def test_malformed_sandbox_value_is_rejected_before_review_or_approval(tmp_path, sandbox):
    from austere.core.tools.implementations.shell.provider import build_execution_provider

    reviewer = _StubReviewer(_safe_result())
    policy = build_default_tool_policy()
    policy.approval_mode = ApprovalMode.AUTO_EDITS
    approvals = []
    provider = build_execution_provider(mode="host", workspace=[str(tmp_path)])
    executor = ToolExecutor(
        provider,
        policy=policy,
        approval_callback=lambda invocation: approvals.append(invocation),
        safety_reviewer=reviewer,
        execution_sandboxed=True,
    )
    invocation = ToolInvocation(
        tool_name="bash",
        arguments={
            "command": "echo hi",
            "explanation": "test malformed sandbox value",
            "prefix": "echo",
            "sandbox": sandbox,
        },
        run_id="run-1",
        node_id="tools",
    )

    outcome = await executor.execute(invocation, invocation_id="inv-1")

    assert outcome.result.status == "error"
    assert outcome.result.text == "Error: sandbox must be a boolean"
    assert outcome.invocation.arguments["sandbox"] is sandbox
    assert reviewer.reviewed == []
    assert approvals == []


@pytest.mark.asyncio
async def test_policy_event_declares_no_pending_review_in_manual_mode():
    # manual 不审查：policy 事件必须如实声明"接下来是人工审批"，
    # 否则 TUI 会打出一行永远等不到结果的"审查中"。
    reviewer = _StubReviewer(_safe_result())
    policy = build_default_tool_policy()
    policy.approval_mode = ApprovalMode.MANUAL
    executor = ToolExecutor(
        _provider(),
        policy=policy,
        approval_callback=lambda inv: ToolApprovalResult(approved=True, continue_batch=True, continue_graph=True),
        safety_reviewer=reviewer,
    )
    outcome = await executor.execute(_bash_invocation(), invocation_id="inv-1")

    policy_event = next(event for event in outcome.events if event.kind == ToolAuditKind.POLICY_DECIDED)
    assert policy_event.payload["pending_safety_review"] is False
    assert reviewer.reviewed == []


@pytest.mark.asyncio
async def test_manual_mode_without_callback_denies_commands():
    # headless 语义：manual 下没有人可问就等于没有批准——无审批回调时命令被拒，
    # 不存在"审查判 safe 于是无人值守放行"的口子。
    reviewer = _StubReviewer(_safe_result())
    journal = _RecordingJournal()
    policy = build_default_tool_policy()
    policy.approval_mode = ApprovalMode.MANUAL
    executor = ToolExecutor(
        _provider(),
        policy=policy,
        journal=journal,
        safety_reviewer=reviewer,
    )
    outcome = await executor.execute(_bash_invocation(), invocation_id="inv-1")

    assert outcome.result.status == "denied"
    assert reviewer.reviewed == []
    assert journal.approval_required == ["inv-1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [_uncertain_result(), _dangerous_result(), _unavailable_result()])
async def test_non_safe_verdicts_route_to_manual_approval_with_verdict_attached(result):
    reviewer = _StubReviewer(result)
    journal = _RecordingJournal()
    seen: list[ToolInvocation] = []

    async def _approval(invocation):
        seen.append(invocation)
        return ToolApprovalResult(approved=True, continue_batch=True, continue_graph=True)

    executor = _executor(reviewer, approval_callback=_approval, journal=journal)
    outcome = await executor.execute(_bash_invocation(), invocation_id="inv-1")

    assert outcome.result.status == "ok"
    assert len(seen) == 1
    assert seen[0].safety_review == result
    assert journal.approval_required == ["inv-1"]
    kinds = [event.kind for event in outcome.events]
    assert ToolAuditKind.SAFETY_REVIEWED in kinds
    assert ToolAuditKind.APPROVAL_REQUIRED in kinds


@pytest.mark.asyncio
async def test_safety_reviewed_event_names_the_call_it_judged():
    # The event is durable so a restored run can put the verdict back on the
    # call it judged; without the call identity that is a guess.
    async def _approval(invocation):
        return ToolApprovalResult(approved=True, continue_batch=True, continue_graph=True)

    executor = _executor(_StubReviewer(_dangerous_result()), approval_callback=_approval)
    invocation = replace(_bash_invocation("rm -rf build"), tool_call_id="call-7")
    outcome = await executor.execute(invocation, invocation_id="inv-7")

    [reviewed] = [event for event in outcome.events if event.kind == ToolAuditKind.SAFETY_REVIEWED]
    assert reviewed.payload["tool_call_id"] == "call-7"
    assert reviewed.payload["invocation_id"] == "inv-7"
    assert reviewed.payload["verdict"] == "dangerous"


@pytest.mark.asyncio
async def test_dangerous_verdict_denied_by_user_returns_denied():
    reviewer = _StubReviewer(_dangerous_result())

    async def _approval(invocation):
        return ToolApprovalResult(approved=False, continue_batch=False, continue_graph=True)

    executor = _executor(reviewer, approval_callback=_approval)
    outcome = await executor.execute(_bash_invocation("rm -rf /"), invocation_id="inv-1")

    assert outcome.result.status == "denied"


@pytest.mark.asyncio
async def test_unavailable_review_never_auto_approves():
    reviewer = _StubReviewer(_unavailable_result())
    executor = _executor(reviewer, approval_callback=None)
    outcome = await executor.execute(_bash_invocation(), invocation_id="inv-1")

    # 没有审批回调时降级为拒绝，而不是因审查失败而放行。
    assert outcome.result.status == "denied"


@pytest.mark.asyncio
async def test_non_command_execution_tool_is_not_reviewed():
    reviewer = _StubReviewer(_safe_result())
    seen: list[str] = []

    async def _approval(invocation):
        seen.append(invocation.tool_name)
        return ToolApprovalResult(approved=True, continue_batch=True, continue_graph=True)

    executor = _executor(reviewer, approval_callback=_approval)
    invocation = ToolInvocation(
        tool_name="bash_kill",
        arguments={"task_id": "t1"},
        run_id="run-1",
        node_id="tools",
    )
    outcome = await executor.execute(invocation, invocation_id="inv-1")

    assert outcome.result.status == "ok"
    assert reviewer.reviewed == []
    assert seen == ["bash_kill"]


@pytest.mark.asyncio
async def test_writes_fs_auto_approves_without_review_in_auto_edits_mode():
    reviewer = _StubReviewer(_dangerous_result())
    executor = _executor(reviewer, approval_callback=None)
    invocation = ToolInvocation(
        tool_name="write_file",
        arguments={"file_path": "x.txt", "content": "hi"},
        run_id="run-1",
        node_id="tools",
    )
    outcome = await executor.execute(invocation, invocation_id="inv-1")

    assert outcome.result.status == "ok"
    assert reviewer.reviewed == []


@pytest.mark.asyncio
async def test_prefix_allow_rule_skips_review():
    reviewer = _StubReviewer(_dangerous_result())
    policy = build_default_tool_policy()
    policy.rules.insert(
        0,
        PolicyRule(
            decision=PolicyDecision.ALLOW,
            tool_names=frozenset({"bash"}),
            argument_matcher=lambda inv: str(inv.arguments.get("command", "")).startswith("git status"),
            name="project_bash_prefix_auto_approve",
        ),
    )
    executor = _executor(reviewer, approval_callback=None, policy=policy)
    outcome = await executor.execute(_bash_invocation("git status --short"), invocation_id="inv-1")

    assert outcome.result.status == "ok"
    assert reviewer.reviewed == []


@pytest.mark.asyncio
async def test_no_reviewer_falls_back_to_manual_approval():
    seen: list[str] = []

    async def _approval(invocation):
        seen.append(invocation.tool_name)
        assert invocation.safety_review is None
        return ToolApprovalResult(approved=True, continue_batch=True, continue_graph=True)

    executor = _executor(None, approval_callback=_approval)
    outcome = await executor.execute(_bash_invocation(), invocation_id="inv-1")

    assert outcome.result.status == "ok"
    assert seen == ["bash"]


@pytest.mark.asyncio
async def test_manual_mode_still_honors_remembered_bash_prefix(tmp_path):
    # 有意保留的例外：用户自己在审批面板选 remember 记下的前缀，经
    # install_into_policy 排在所有非 DENY 规则之前，因此在**每个**档位（含 manual）
    # 都于 PolicySet.decide() 阶段 ALLOW——既不审查也不再问人。manual 的承诺是
    # "未被用户显式记忆的命令都要人审"，而不是"每条命令都要人审"。
    from austere.core.tools.implementations.shell.bash_prefix_approval import BashApprovalPrefixStore

    reviewer = _StubReviewer(_safe_result())
    policy = build_default_tool_policy()
    policy.approval_mode = ApprovalMode.MANUAL
    store = BashApprovalPrefixStore(tmp_path)
    store.add("git status *")
    store.install_into_policy(policy)
    approvals: list[ToolInvocation] = []

    executor = ToolExecutor(
        _provider(),
        policy=policy,
        approval_callback=approvals.append,
        safety_reviewer=reviewer,
    )
    outcome = await executor.execute(_bash_invocation("git status --short"), invocation_id="inv-1")

    assert outcome.result.status == "ok"
    assert approvals == []
    assert reviewer.reviewed == []


@pytest.mark.asyncio
async def test_review_skipped_in_auto_mode():
    # auto 档一切 REQUIRE_APPROVAL 已自动放行，审查永不触发。
    reviewer = _StubReviewer(_safe_result())
    policy = build_default_tool_policy()
    policy.approval_mode = ApprovalMode.AUTO
    executor = ToolExecutor(
        _provider(),
        policy=policy,
        approval_callback=lambda inv: ToolApprovalResult(approved=True, continue_batch=True, continue_graph=True),
        safety_reviewer=reviewer,
    )
    outcome = await executor.execute(_bash_invocation(), invocation_id="inv-1")
    assert outcome.result.status == "ok"
    assert reviewer.reviewed == []


def test_approval_mode_cycle_has_three_tiers_in_order():
    assert APPROVAL_MODE_CYCLE == (
        ApprovalMode.MANUAL,
        ApprovalMode.AUTO_EDITS,
        ApprovalMode.AUTO,
    )
    assert next_approval_mode(ApprovalMode.MANUAL) == ApprovalMode.AUTO_EDITS
    assert next_approval_mode(ApprovalMode.AUTO_EDITS) == ApprovalMode.AUTO
    assert next_approval_mode(ApprovalMode.AUTO) == ApprovalMode.MANUAL
    assert approval_mode_label(ApprovalMode.AUTO_EDITS) == "auto edits"


def test_should_auto_approve_matrix_in_auto_edits_mode():
    policy = build_default_tool_policy()
    policy.approval_mode = ApprovalMode.AUTO_EDITS

    def _inv(risk: RiskLevel) -> ToolInvocation:
        return ToolInvocation(
            tool_name="t",
            arguments={},
            run_id="run-1",
            node_id="tools",
            risk=risk,
        )

    assert policy.should_auto_approve(_inv(RiskLevel.READS_FS)) is True
    assert policy.should_auto_approve(_inv(RiskLevel.WRITES_FS)) is True
    assert policy.should_auto_approve(_inv(RiskLevel.RUNS_CODE)) is False
    assert policy.should_auto_approve(_inv(RiskLevel.NETWORK)) is False
    assert policy.should_auto_approve(_inv(RiskLevel.DANGEROUS)) is False
    assert policy.should_auto_approve(_inv(RiskLevel.USER_INPUT)) is False


@pytest.mark.asyncio
async def test_sandbox_false_resolves_dangerous_and_reaches_tool():
    # Contract: `sandbox` must NOT be resolver-only. resolve_bash_risk marks
    # sandbox=false DANGEROUS, but the flag must ALSO survive
    # _strip_resolver_only_args and reach the tool — otherwise an approved
    # per-call sandbox escape would silently run sandboxed. (`prefix` IS resolver-only.)
    from austere.core.tools.implementations.shell.command_risk import resolve_bash_risk

    assert resolve_bash_risk({"command": "echo hi", "prefix": "echo", "sandbox": False}) == RiskLevel.DANGEROUS

    received: dict = {}

    def _spy(**kwargs):
        received.update(kwargs)
        return "ran"

    provider = LocalToolProvider(provider_name="first_party")
    provider.register(
        "bash",
        "run",
        {"type": "object", "properties": {}},
        _spy,
        risk=RiskLevel.RUNS_CODE,
        resolve_risk=resolve_bash_risk,
        resolver_only_args=frozenset({"prefix"}),
        category=ToolCategory.EXECUTION,
    )
    executor = ToolExecutor(provider)
    invocation = ToolInvocation(
        tool_name="bash",
        arguments={"command": "echo hi", "prefix": "echo", "sandbox": False},
        run_id="r",
        node_id="tools",
    )

    await executor.execute(invocation, policy_result=PolicyDecision.ALLOW, invocation_id="i1")

    assert received.get("sandbox") is False  # escape flag reached the tool
    assert "prefix" not in received  # resolver-only arg was stripped
    assert received.get("command") == "echo hi"


def test_bash_registration_keeps_sandbox_out_of_resolver_only_args(tmp_path):
    from austere.core.tools.implementations.shell.provider import build_execution_provider

    provider = build_execution_provider(mode="host", workspace=[str(tmp_path)])
    bash_def = next(d for d in provider.list() if d.name in {"bash", "shell"})
    # `prefix` is resolver-only; `sandbox` must NOT be, or the escape flag would
    # be stripped by _strip_resolver_only_args before reaching the tool.
    assert bash_def.resolver_only_args == frozenset({"prefix"})
    assert "sandbox" not in bash_def.resolver_only_args
