from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.provider import RiskLevel


class PolicyDecision(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_APPROVAL = "require_approval"


class ApprovalMode(StrEnum):
    MANUAL = "manual"
    AUTO_EDITS = "auto_edits"
    AUTO = "auto"


APPROVAL_MODE_CYCLE = (
    ApprovalMode.MANUAL,
    ApprovalMode.AUTO_EDITS,
    ApprovalMode.AUTO,
)


def approval_mode_label(mode: ApprovalMode) -> str:
    if mode == ApprovalMode.AUTO_EDITS:
        return "auto edits"
    return mode.value


def next_approval_mode(mode: ApprovalMode) -> ApprovalMode:
    index = APPROVAL_MODE_CYCLE.index(mode)
    return APPROVAL_MODE_CYCLE[(index + 1) % len(APPROVAL_MODE_CYCLE)]


@dataclass(frozen=True)
class PolicyResult:
    decision: PolicyDecision
    reason: str = ""
    rule_name: str = ""
    continue_batch: bool = False
    continue_graph: bool = True


@dataclass(frozen=True)
class PolicyRule:
    decision: PolicyDecision
    tool_names: frozenset[str] | None = None
    risks: frozenset[RiskLevel] | None = None
    node_ids: frozenset[str] | None = None
    providers: frozenset[str] | None = None
    reason: str = ""
    name: str = ""
    argument_matcher: Callable[[ToolInvocation], bool] | None = None
    continue_batch: bool = False
    continue_graph: bool = True

    def matches(self, inv: ToolInvocation) -> bool:
        if self.tool_names is not None and inv.tool_name not in self.tool_names:
            return False
        if self.risks is not None and inv.risk not in self.risks:
            return False
        if self.node_ids is not None and inv.node_id not in self.node_ids:
            return False
        if self.providers is not None and inv.provider not in self.providers:
            return False
        if self.argument_matcher is not None and not self.argument_matcher(inv):
            return False
        return True


class PolicySet:
    def __init__(
        self,
        rules: list[PolicyRule] | None = None,
        *,
        default_decision: PolicyDecision = PolicyDecision.ALLOW,
        default_reason: str = "",
        auto_approve: bool = False,
        approval_mode: ApprovalMode | str | None = None,
        review_plans_in_auto: bool = False,
    ):
        self.rules = rules or []
        self.default_decision = default_decision
        self.default_reason = default_reason
        # Keep exit_plan_mode on the human review path even in AUTO mode.
        # Off by default (auto approves the plan); embedders that review plans turn it on.
        self.review_plans_in_auto = review_plans_in_auto
        # Session-level approval mode. ToolExecutor consults this only after
        # a rule has returned REQUIRE_APPROVAL, so DENY rules still win.
        # Sessions flip this in response to the user (e.g. a key binding) so the
        # policy stays the single source of truth instead of a UI-layer global.
        if approval_mode is None:
            self.approval_mode = ApprovalMode.AUTO if auto_approve else ApprovalMode.MANUAL
        else:
            self.approval_mode = ApprovalMode(approval_mode)

    @property
    def auto_approve(self) -> bool:
        return self.approval_mode == ApprovalMode.AUTO

    @auto_approve.setter
    def auto_approve(self, value: bool) -> None:
        self.approval_mode = ApprovalMode.AUTO if value else ApprovalMode.MANUAL

    def should_auto_approve(self, inv: ToolInvocation) -> bool:
        if inv.risk == RiskLevel.USER_INPUT:
            return False
        if self.approval_mode == ApprovalMode.AUTO:
            return not (self.review_plans_in_auto and inv.tool_name == "exit_plan_mode")
        if self.approval_mode == ApprovalMode.AUTO_EDITS:
            return inv.risk in {RiskLevel.READS_FS, RiskLevel.WRITES_FS}
        return False

    def cycle_approval_mode(self) -> ApprovalMode:
        self.approval_mode = next_approval_mode(self.approval_mode)
        return self.approval_mode

    def decide(self, inv: ToolInvocation) -> PolicyResult:
        for rule in self.rules:
            if rule.matches(inv):
                return PolicyResult(
                    decision=rule.decision,
                    reason=rule.reason,
                    rule_name=rule.name,
                    continue_batch=rule.continue_batch,
                    continue_graph=rule.continue_graph,
                )
        return PolicyResult(decision=self.default_decision, reason=self.default_reason)


def normalize_policy_result(result: PolicyDecision | PolicyResult) -> PolicyResult:
    if isinstance(result, PolicyResult):
        return result
    return PolicyResult(decision=result)


def build_default_tool_policy() -> PolicySet:
    return PolicySet(
        [
            # Plan review gate: exit_plan_mode is SAFE-risk, so approval-mode
            # auto-approval stays off in manual/auto_edits (the human reviews
            # the plan) while `auto` mode auto-approves, matching the
            # convention for other approval-requiring tools.
            PolicyRule(
                decision=PolicyDecision.REQUIRE_APPROVAL,
                tool_names=frozenset({"exit_plan_mode"}),
                reason="Exiting plan mode submits the plan for user review.",
                name="plan_exit_requires_review",
            ),
            PolicyRule(
                decision=PolicyDecision.REQUIRE_APPROVAL,
                risks=frozenset({RiskLevel.WRITES_FS, RiskLevel.RUNS_CODE, RiskLevel.NETWORK, RiskLevel.DANGEROUS}),
                reason="This tool can modify state, execute code, or reach the network.",
                name="manual_approval_for_risky_tools",
            ),
        ]
    )


def build_open_tool_policy_for_tests() -> PolicySet:
    return PolicySet()
