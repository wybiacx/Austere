from __future__ import annotations

import pytest

from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider


@pytest.mark.asyncio
async def test_executor_strips_resolver_only_args_after_risk_resolution():
    from austere.core.tools.contracts.invocation import ToolInvocation
    from austere.core.tools.flow.outcome import ToolAuditKind
    from austere.core.tools.flow.policy import PolicyDecision, PolicyRule, PolicySet
    from austere.core.tools.providers import RiskLevel

    received: dict = {}
    resolver_seen: dict = {}

    def run(command: str) -> str:
        received["command"] = command
        return "ran"

    def resolve_risk(arguments: dict) -> RiskLevel:
        resolver_seen["arguments"] = dict(arguments)
        return RiskLevel.SAFE

    provider = LocalToolProvider()
    provider.register(
        "run",
        "Run a command.",
        {
            "type": "object",
            "properties": {
                "command": {"type": "string"},
                "prefix": {"type": "string"},
            },
            "required": ["command"],
        },
        run,
        risk=RiskLevel.RUNS_CODE,
        resolve_risk=resolve_risk,
        resolver_only_args=frozenset({"prefix"}),
    )
    policy = PolicySet(
        [
            PolicyRule(
                decision=PolicyDecision.REQUIRE_APPROVAL,
                risks=frozenset({RiskLevel.RUNS_CODE}),
                name="code",
            )
        ]
    )

    outcome = await ToolExecutor(provider, policy=policy).execute(
        ToolInvocation(
            tool_name="run",
            arguments={"command": "echo hi", "prefix": "echo"},
            run_id="r",
            node_id="tools",
        )
    )

    assert outcome.policy.decision == PolicyDecision.ALLOW
    assert outcome.result.status == "ok"
    assert outcome.result.text == "ran"
    assert resolver_seen["arguments"] == {"command": "echo hi", "prefix": "echo"}
    assert received == {"command": "echo hi"}
    started = next(event for event in outcome.events if event.kind == ToolAuditKind.TOOL_INVOCATION_STARTED)
    assert started.payload["arguments"] == {"command": "echo hi"}


@pytest.mark.asyncio
async def test_executor_logs_resolver_failure_and_falls_back_to_static_risk(caplog):
    from austere.core.tools.contracts.invocation import ToolInvocation
    from austere.core.tools.flow.policy import PolicyDecision, PolicyRule, PolicySet
    from austere.core.tools.providers import RiskLevel

    def run(command: str) -> str:
        return command

    def resolve_risk(_arguments: dict) -> RiskLevel:
        raise RuntimeError("resolver broke")

    provider = LocalToolProvider()
    provider.register(
        "run",
        "Run a command.",
        {
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
        run,
        risk=RiskLevel.RUNS_CODE,
        resolve_risk=resolve_risk,
    )
    policy = PolicySet(
        [
            PolicyRule(
                decision=PolicyDecision.REQUIRE_APPROVAL,
                risks=frozenset({RiskLevel.RUNS_CODE}),
                name="code",
            )
        ]
    )

    with caplog.at_level("DEBUG", logger="austere.core.tools.flow.executor"):
        decision = ToolExecutor(provider, policy=policy).evaluate_policy(
            ToolInvocation(
                tool_name="run",
                arguments={"command": "echo hi"},
                run_id="r",
                node_id="tools",
            )
        )

    assert decision.decision == PolicyDecision.REQUIRE_APPROVAL
    assert "Tool risk resolver failed; falling back to static risk" in caplog.text


def test_execution_provider_marks_prefix_as_resolver_only(tmp_path):
    import os

    from austere.core.tools.implementations.shell.provider import build_execution_provider

    provider = build_execution_provider(mode="host", workspace=[str(tmp_path)])
    tool_name = "shell" if os.name == "nt" else "bash"
    definition = next(definition for definition in provider.list() if definition.name == tool_name)

    assert definition.resolve_risk is not None
    assert definition.resolver_only_args == frozenset({"prefix"})
    assert definition.schema["required"] == ["command", "explanation", "prefix"]
    command_description = definition.schema["properties"]["command"]["description"]
    assert "remembered approval prefixes" in command_description
    assert "multi-command continuations" in command_description
    assert "only skip manual approval" in command_description
    assert "hard guards" in command_description
    prefix_description = definition.schema["properties"]["prefix"]["description"]
    assert "command='which gcc', prefix='which'" in prefix_description
    assert "excluding ordinary arguments" in prefix_description


@pytest.mark.asyncio
async def test_executor_attaches_preview_before_approval():
    from austere.core.tools.contracts.approval import ToolApprovalResult
    from austere.core.tools.contracts.invocation import ToolInvocation
    from austere.core.tools.contracts.preview import ToolPreview
    from austere.core.tools.flow.policy.set import PolicyDecision

    provider = LocalToolProvider()
    provider.register(
        "edit",
        "Edit a file.",
        {"type": "object", "properties": {}},
        lambda: "ok",
        preview=lambda: ToolPreview(tool="edit", path="p", kind="diff", diff="d"),
    )

    seen: dict = {}

    async def callback(invocation: ToolInvocation) -> ToolApprovalResult:
        seen["preview"] = invocation.preview
        return ToolApprovalResult(approved=False, continue_batch=False, continue_graph=False)

    executor = ToolExecutor(provider, approval_callback=callback)
    invocation = ToolInvocation(tool_name="edit", arguments={}, run_id="r", node_id="n")

    await executor.execute(invocation, policy_result=PolicyDecision.REQUIRE_APPROVAL)

    assert seen["preview"] is not None
    assert seen["preview"].diff == "d"


@pytest.mark.asyncio
async def test_executor_policy_deny_skips_preflight():
    from austere.core.tools.contracts.invocation import ToolInvocation
    from austere.core.tools.contracts.preview import ToolPreflight
    from austere.core.tools.flow.policy.set import PolicyDecision

    calls = {"preflight": 0}
    provider = LocalToolProvider()
    provider.register(
        "edit",
        "Edit a file.",
        {"type": "object", "properties": {}},
        lambda: "ok",
        preflight=lambda: (
            calls.__setitem__("preflight", calls["preflight"] + 1)
            or ToolPreflight(tool="edit", status="invalid", message="Error: no match")
        ),
    )

    outcome = await ToolExecutor(provider).execute(
        ToolInvocation(tool_name="edit", arguments={}, run_id="r", node_id="n"),
        policy_result=PolicyDecision.DENY,
    )

    assert calls["preflight"] == 0
    assert outcome.result.status == "denied"


@pytest.mark.asyncio
async def test_executor_preflight_invalid_skips_approval_and_invoke():
    from austere.core.tools.contracts.invocation import ToolInvocation
    from austere.core.tools.contracts.preview import ToolPreflight, ToolPreview
    from austere.core.tools.flow.policy.set import PolicyDecision

    calls = {"approval": 0, "invoke": 0}
    provider = LocalToolProvider()
    provider.register(
        "edit",
        "Edit a file.",
        {"type": "object", "properties": {}},
        lambda: calls.__setitem__("invoke", calls["invoke"] + 1) or "ok",
        preflight=lambda: ToolPreflight(
            tool="edit",
            status="invalid",
            preview=ToolPreview(tool="edit", path="p", kind="error", error="expected 1 replacement(s), found 0"),
            message=(
                "Error: update_file could not apply because "
                "old_string not found in file (0 matches). "
                "File was not changed."
            ),
        ),
    )

    def approve(_invocation):
        calls["approval"] += 1
        return True

    outcome = await ToolExecutor(provider, approval_callback=approve).execute(
        ToolInvocation(tool_name="edit", arguments={}, run_id="r", node_id="n"),
        policy_result=PolicyDecision.REQUIRE_APPROVAL,
    )

    assert calls == {"approval": 0, "invoke": 0}
    assert outcome.result.status == "error"
    assert "File was not changed" in outcome.result.text
    assert "old_string not found" in outcome.result.text
    assert outcome.result.filesystem_effect is None


@pytest.mark.asyncio
async def test_executor_preflight_ok_reuses_preview_for_manual_approval():
    from austere.core.tools.contracts.approval import ToolApprovalResult
    from austere.core.tools.contracts.invocation import ToolInvocation
    from austere.core.tools.contracts.preview import ToolPreflight, ToolPreview
    from austere.core.tools.flow.policy.set import PolicyDecision

    preview = ToolPreview(tool="edit", path="p", kind="diff", diff="d")
    provider = LocalToolProvider()
    provider.register(
        "edit",
        "Edit a file.",
        {"type": "object", "properties": {}},
        lambda: "ok",
        preview=lambda: ToolPreview(tool="edit", path="p", kind="diff", diff="fallback"),
        preflight=lambda: ToolPreflight(tool="edit", status="ok", preview=preview),
    )
    seen = {}

    async def callback(invocation: ToolInvocation) -> ToolApprovalResult:
        seen["preview"] = invocation.preview
        return ToolApprovalResult(approved=False, continue_batch=False, continue_graph=False)

    await ToolExecutor(provider, approval_callback=callback).execute(
        ToolInvocation(tool_name="edit", arguments={}, run_id="r", node_id="n"),
        policy_result=PolicyDecision.REQUIRE_APPROVAL,
    )

    assert seen["preview"] is preview


@pytest.mark.asyncio
async def test_executor_preflight_ok_auto_approval_invokes_without_callback():
    from austere.core.tools.contracts.invocation import ToolInvocation
    from austere.core.tools.contracts.preview import ToolPreflight, ToolPreview
    from austere.core.tools.flow.policy import ApprovalMode, PolicyDecision, PolicyRule, PolicySet
    from austere.core.tools.providers import RiskLevel

    calls = {"approval": 0, "invoke": 0}
    provider = LocalToolProvider()
    provider.register(
        "edit",
        "Edit a file.",
        {"type": "object", "properties": {}},
        lambda: calls.__setitem__("invoke", calls["invoke"] + 1) or "ok",
        risk=RiskLevel.WRITES_FS,
        preflight=lambda: ToolPreflight(
            tool="edit",
            status="ok",
            preview=ToolPreview(tool="edit", path="p", kind="diff", diff="d"),
        ),
    )
    policy = PolicySet(
        [
            PolicyRule(
                decision=PolicyDecision.REQUIRE_APPROVAL,
                risks=frozenset({RiskLevel.WRITES_FS}),
                name="writes",
            )
        ],
        approval_mode=ApprovalMode.AUTO_EDITS,
    )

    outcome = await ToolExecutor(
        provider,
        policy=policy,
        approval_callback=lambda _invocation: calls.__setitem__("approval", calls["approval"] + 1) or False,
    ).execute(ToolInvocation(tool_name="edit", arguments={}, run_id="r", node_id="n"))

    assert calls == {"approval": 0, "invoke": 1}
    assert outcome.result.status == "ok"
    assert outcome.result.text == "ok"
