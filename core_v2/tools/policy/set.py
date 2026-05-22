
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from core_v2.tools.providers.base import RiskLevel

class PolicyDecision(str, Enum):
    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_APPROVAL = "require_approval"


@dataclass
class Invocation:
    tool_name: str
    arguments: dict[str, Any]
    run_id: str = ""
    node_id: str = ""
    tool_call_id: str = ""
    risk: RiskLevel | None = None
    provider: str = ""
    metadata: dict[str, Any] | None = None


@dataclass(frozen=True)
class PolicyResult:
    decision: PolicyDecision
    reason: str = ""
    rule_name: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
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
    continue_batch: bool = False
    continue_graph: bool = True

    def matches(self, inv: Invocation) -> bool:
        if self.tool_names is not None and inv.tool_name not in self.tool_names:
            return False
        if self.risks is not None and inv.risk not in self.risks:
            return False
        if self.node_ids is not None and inv.node_id not in self.node_ids:
            return False
        if self.providers is not None and inv.provider not in self.providers:
            return False
        return True


class PolicySet:

    def __init__(
        self,
        rules: list[PolicyRule] | None = None,
        *,
        default_decision: PolicyDecision = PolicyDecision.ALLOW,
        default_reason: str = "",
    ):
        self.rules = rules or []
        self.default_decision = default_decision
        self.default_reason = default_reason

    def decide(self, inv: Invocation) -> PolicyResult:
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
