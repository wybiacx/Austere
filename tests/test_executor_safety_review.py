"""ToolExecutor 在 fs_auto_safety 模式下的 LLM 安全审查流测试。"""

from __future__ import annotations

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
from austere.core.tools.flow.safety_review import LLM_SAFETY_REVIEW_SAFE_REASON
from austere.core.tools.providers.local import LocalToolProvider


class _StubReviewer:
    def __init__(self, result: SafetyReviewResult):
        self.result = result
        self.reviewed: list[ToolInvocation] = []

    async def review(self, invocation: ToolInvocation) -> SafetyReviewResult:
        self.reviewed.append(invocation)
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
    policy.approval_mode = ApprovalMode.FS_AUTO_SAFETY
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


@pytest.mark.asyncio
async def test_policy_event_has_no_pending_review_outside_safety_mode():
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
async def test_writes_fs_auto_approves_without_review_in_safety_mode():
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
async def test_no_reviewer_in_safety_mode_falls_back_to_manual():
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
async def test_review_skipped_outside_safety_mode():
    reviewer = _StubReviewer(_safe_result())
    policy = build_default_tool_policy()
    executor = ToolExecutor(
        _provider(),
        policy=policy,
        approval_callback=lambda inv: ToolApprovalResult(approved=True, continue_batch=True, continue_graph=True),
        safety_reviewer=reviewer,
    )
    for mode in (ApprovalMode.MANUAL, ApprovalMode.FS_AUTO, ApprovalMode.AUTO):
        policy.approval_mode = mode
        outcome = await executor.execute(_bash_invocation(), invocation_id="inv-1")
        assert outcome.result.status == "ok"
    assert reviewer.reviewed == []


def test_approval_mode_cycle_has_four_tiers_in_order():
    assert APPROVAL_MODE_CYCLE == (
        ApprovalMode.MANUAL,
        ApprovalMode.FS_AUTO,
        ApprovalMode.FS_AUTO_SAFETY,
        ApprovalMode.AUTO,
    )
    assert next_approval_mode(ApprovalMode.FS_AUTO) == ApprovalMode.FS_AUTO_SAFETY
    assert next_approval_mode(ApprovalMode.FS_AUTO_SAFETY) == ApprovalMode.AUTO
    assert approval_mode_label(ApprovalMode.FS_AUTO_SAFETY) == "fs auto+safety"


def test_should_auto_approve_matrix_in_safety_mode():
    policy = build_default_tool_policy()
    policy.approval_mode = ApprovalMode.FS_AUTO_SAFETY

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
