from __future__ import annotations

from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.flow.policy import (
    PolicyDecision,
    build_default_tool_policy,
    build_open_tool_policy_for_tests,
)
from austere.core.tools.providers import (
    RiskLevel,
)


def test_default_tool_policy_requires_approval_for_risky_tools():
    policy = build_default_tool_policy()
    invocation = ToolInvocation(
        tool_name="bash",
        arguments={"command": "echo hi"},
        run_id="run_policy",
        node_id="tools",
        risk=RiskLevel.RUNS_CODE,
    )

    decision = policy.decide(invocation)

    assert decision.decision == PolicyDecision.REQUIRE_APPROVAL
    assert decision.rule_name == "manual_approval_for_risky_tools"


def test_open_tool_policy_for_tests_allows_risky_tools():
    policy = build_open_tool_policy_for_tests()
    invocation = ToolInvocation(
        tool_name="bash",
        arguments={"command": "echo hi"},
        run_id="run_policy",
        node_id="tools",
        risk=RiskLevel.RUNS_CODE,
    )

    assert policy.decide(invocation).decision == PolicyDecision.ALLOW
