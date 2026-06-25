from __future__ import annotations

import json

import pytest

from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.policy import PolicyDecision, PolicyRule, PolicySet
from austere.core.tools.implementations.shell.bash_prefix_approval import (
    BASH_APPROVAL_PREFIX_RULE_NAME,
    BashApprovalPrefix,
    BashApprovalPrefixStore,
    derive_bash_approval_pattern,
    prefix_matches_invocation,
)
from austere.core.tools.providers import RiskLevel
from austere.core.tools.providers.local import LocalToolProvider


def test_bash_prefix_matches_token_prefix():
    prefix = BashApprovalPrefix(pattern="uv run *")

    assert prefix_matches_invocation(prefix, "bash", {"command": "uv run pytest"}) is True
    assert prefix_matches_invocation(prefix, "bash", {"command": "uv run pytest | cat"}) is True
    assert prefix_matches_invocation(prefix, "bash", {"command": "uv run pytest&&echo x"}) is True
    assert prefix_matches_invocation(prefix, "bash", {"command": "uv run pytest > out.txt"}) is True
    assert prefix_matches_invocation(prefix, "bash", {"command": "uv runner pytest"}) is False
    assert (
        prefix_matches_invocation(
            prefix,
            "bash",
            {"command": "cd /work && uv run pytest | tail -20", "prefix": "uv run pytest"},
        )
        is False
    )


@pytest.mark.parametrize("command", ["uv run|cat", "uv run&&echo x", "uv run>out.txt"])
def test_bash_prefix_matches_attached_shell_metacharacters_after_prefix(command: str):
    prefix = BashApprovalPrefix(pattern="uv run *")

    assert prefix_matches_invocation(prefix, "bash", {"command": command}) is True


def test_bash_prefix_store_loads_missing_file_as_empty(tmp_path):
    store = BashApprovalPrefixStore(tmp_path)

    assert store.load() == []
    assert store.last_error == ""


def test_bash_prefix_store_add_is_idempotent(tmp_path):
    store = BashApprovalPrefixStore(tmp_path)

    assert store.add("uv run *") == "uv run *"
    assert store.add("uv   run   *") == "uv run *"

    data = json.loads(store.path.read_text(encoding="utf-8"))
    assert data["prefixes"] == [{"enabled": True, "pattern": "uv run *", "tools": ["bash", "shell"]}]


def test_bash_prefix_store_invalid_json_returns_no_prefixes(tmp_path):
    store = BashApprovalPrefixStore(tmp_path)
    store.path.parent.mkdir(parents=True)
    store.path.write_text("{bad json", encoding="utf-8")

    assert store.load() == []
    assert "Cannot load bash approval prefixes" in store.last_error


def test_derive_bash_approval_pattern_prefers_declared_prefix():
    assert derive_bash_approval_pattern({"command": "uv run pytest", "prefix": "uv run"}) == "uv run *"
    assert derive_bash_approval_pattern({"command": "uv run pytest", "prefix": "uv run pytest"}) == "uv run *"


def test_derive_bash_approval_pattern_uses_command_tokens_without_prefix():
    assert derive_bash_approval_pattern({"command": "uv run pytest"}) == "uv run *"
    assert derive_bash_approval_pattern({"command": "pytest"}) == "pytest *"


def test_derive_bash_approval_pattern_rejects_spoofed_prefix():
    with pytest.raises(ValueError, match="does not match"):
        derive_bash_approval_pattern({"command": "rm -rf .", "prefix": "uv run pytest"})


def test_derive_bash_approval_pattern_allows_compound_command_with_matching_prefix():
    assert (
        derive_bash_approval_pattern({"command": "uv run pytest | tail -20", "prefix": "uv run pytest"})
        == "uv run *"
    )
    assert derive_bash_approval_pattern({"command": "uv run pytest | tail -20"}) == "uv run *"


@pytest.mark.asyncio
async def test_bash_prefix_policy_allows_matching_command_without_approval(tmp_path):
    store = BashApprovalPrefixStore(tmp_path)
    store.add("uv run *")
    policy = _approval_policy()
    store.install_into_policy(policy)
    approvals = []
    executor = ToolExecutor(_provider(), policy=policy, approval_callback=lambda inv: approvals.append(inv) or False)

    outcome = await executor.execute(
        ToolInvocation(tool_name="bash", arguments={"command": "uv run pytest"}, run_id="run-1", node_id="tools")
    )

    assert approvals == []
    assert outcome.result.status == "ok"
    assert outcome.result.text == "ran uv run pytest"
    assert outcome.policy.decision == PolicyDecision.ALLOW
    assert outcome.result.metadata["policy_rule"] == BASH_APPROVAL_PREFIX_RULE_NAME
    assert outcome.result.metadata["bash_approval_prefix"] == "uv run *"
    assert (
        executor._enrich_invocation(
            ToolInvocation(tool_name="bash", arguments={"command": "uv run pytest"}, run_id="run-1", node_id="tools")
        ).risk
        == RiskLevel.RUNS_CODE
    )


@pytest.mark.asyncio
async def test_bash_prefix_policy_rejects_spoofed_declared_prefix(tmp_path):
    store = BashApprovalPrefixStore(tmp_path)
    store.add("uv run *")
    policy = _approval_policy()
    store.install_into_policy(policy)
    approvals = []
    executor = ToolExecutor(_provider(), policy=policy, approval_callback=lambda inv: approvals.append(inv) or False)

    outcome = await executor.execute(
        ToolInvocation(
            tool_name="bash",
            arguments={"command": "rm -rf .", "prefix": "uv run pytest"},
            run_id="run-1",
            node_id="tools",
        )
    )

    assert [approval.tool_name for approval in approvals] == ["bash"]
    assert outcome.policy.decision == PolicyDecision.REQUIRE_APPROVAL
    assert outcome.result.status == "denied"


@pytest.mark.asyncio
async def test_bash_prefix_policy_allows_matching_compound_command_without_approval(tmp_path):
    store = BashApprovalPrefixStore(tmp_path)
    store.add("uv run *")
    policy = _approval_policy()
    store.install_into_policy(policy)
    approvals = []
    executor = ToolExecutor(_provider(), policy=policy, approval_callback=lambda inv: approvals.append(inv) or False)

    outcome = await executor.execute(
        ToolInvocation(
            tool_name="bash",
            arguments={"command": "uv run pytest && echo x"},
            run_id="run-1",
            node_id="tools",
        )
    )

    assert approvals == []
    assert outcome.result.status == "ok"
    assert outcome.result.text == "ran uv run pytest && echo x"
    assert outcome.policy.decision == PolicyDecision.ALLOW


@pytest.mark.asyncio
async def test_bash_prefix_policy_does_not_override_explicit_deny(tmp_path):
    store = BashApprovalPrefixStore(tmp_path)
    store.add("uv run *")
    policy = PolicySet(
        [
            PolicyRule(
                decision=PolicyDecision.DENY,
                tool_names=frozenset({"bash"}),
                reason="explicit deny wins",
                name="deny_bash",
            ),
            PolicyRule(
                decision=PolicyDecision.REQUIRE_APPROVAL,
                risks=frozenset({RiskLevel.RUNS_CODE}),
                reason="code execution needs approval",
                name="code_approval",
            ),
        ]
    )
    store.install_into_policy(policy)
    approvals = []
    executor = ToolExecutor(_provider(), policy=policy, approval_callback=lambda inv: approvals.append(inv) or True)

    outcome = await executor.execute(
        ToolInvocation(tool_name="bash", arguments={"command": "uv run pytest"}, run_id="run-1", node_id="tools")
    )

    assert approvals == []
    assert outcome.policy.decision == PolicyDecision.DENY
    assert outcome.result.status == "denied"
    assert outcome.result.metadata["policy_rule"] == "deny_bash"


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


def _provider() -> LocalToolProvider:
    provider = LocalToolProvider()
    provider.register(
        "bash",
        "Run a command.",
        {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
        lambda command: f"ran {command}",
        risk=RiskLevel.RUNS_CODE,
        resolver_only_args=frozenset({"prefix"}),
    )
    return provider
