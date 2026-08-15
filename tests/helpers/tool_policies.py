from __future__ import annotations

from austere.core.tools.flow.policy import (
    ApprovalMode,
    PolicyDecision,
    PolicyRule,
    PolicySet,
)
from austere.core.tools.providers import (
    RiskLevel,
)


def _approval_policy() -> PolicySet:
    return PolicySet(
        [
            PolicyRule(
                decision=PolicyDecision.REQUIRE_APPROVAL,
                risks=frozenset({RiskLevel.RUNS_CODE}),
                reason="code execution needs approval",
                name="code_approval",
            )
        ]
    )


def _writes_and_runs_policy(*, approval_mode: ApprovalMode = ApprovalMode.MANUAL) -> PolicySet:
    return PolicySet(
        [
            PolicyRule(
                decision=PolicyDecision.REQUIRE_APPROVAL,
                risks=frozenset({RiskLevel.WRITES_FS, RiskLevel.RUNS_CODE}),
                reason="state changes and code execution need approval",
                name="risky_approval",
            )
        ],
        approval_mode=approval_mode,
    )
