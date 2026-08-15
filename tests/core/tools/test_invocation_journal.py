from __future__ import annotations

import pytest

from austere.core.tools import ToolApprovalResult
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.journal import (
    InMemoryToolInvocationJournal,
    ToolInvocationStatus,
    build_invocation_id,
)
from austere.core.tools.flow.policy import (
    PolicyDecision,
    PolicyRule,
    PolicySet,
)
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.tool_execution import _provider, _run_single_tool_node
from tests.helpers.tool_policies import _approval_policy


def _journal_statuses(journal: InMemoryToolInvocationJournal, invocation_id: str) -> list[ToolInvocationStatus]:
    return [status for status, _payload in journal.events[invocation_id]]


@pytest.mark.asyncio
async def test_m2_tool_journal_records_successful_invocation_lifecycle():
    journal = InMemoryToolInvocationJournal()
    executor = ToolExecutor(_provider(), journal=journal)

    result = await _run_single_tool_node(executor)

    invocation_id = build_invocation_id(
        run_id="run-journal",
        step_id="step-tools",
        tool_call_id="call_1",
        batch_index=0,
    )
    assert result.tool_observations[0].result.status == "ok"
    assert _journal_statuses(journal, invocation_id) == [
        ToolInvocationStatus.PLANNED,
        ToolInvocationStatus.POLICY_DECIDED,
        ToolInvocationStatus.STARTED,
        ToolInvocationStatus.COMPLETED,
    ]


@pytest.mark.asyncio
async def test_m2_tool_journal_records_policy_deny_without_started():
    journal = InMemoryToolInvocationJournal()
    policy = PolicySet(
        [
            PolicyRule(
                decision=PolicyDecision.DENY,
                tool_names=frozenset({"echo"}),
                reason="blocked",
                name="deny_echo",
            )
        ]
    )
    executor = ToolExecutor(_provider(), policy=policy, journal=journal)

    result = await _run_single_tool_node(executor)

    invocation_id = build_invocation_id(
        run_id="run-journal",
        step_id="step-tools",
        tool_call_id="call_1",
        batch_index=0,
    )
    assert result.tool_observations[0].result.status == "denied"
    assert _journal_statuses(journal, invocation_id) == [
        ToolInvocationStatus.PLANNED,
        ToolInvocationStatus.POLICY_DECIDED,
        ToolInvocationStatus.DENIED,
    ]


@pytest.mark.asyncio
async def test_m2_tool_journal_records_approval_approve_and_deny_paths():
    approve_journal = InMemoryToolInvocationJournal()
    approve_executor = ToolExecutor(
        _provider(),
        policy=_approval_policy(),
        approval_callback=lambda _invocation: ToolApprovalResult(
            approved=True,
            continue_batch=True,
            continue_graph=True,
        ),
        journal=approve_journal,
    )

    await _run_single_tool_node(approve_executor, tool_name="bash", arguments='{"command": "run"}')

    invocation_id = build_invocation_id(
        run_id="run-journal",
        step_id="step-tools",
        tool_call_id="call_1",
        batch_index=0,
    )
    assert _journal_statuses(approve_journal, invocation_id) == [
        ToolInvocationStatus.PLANNED,
        ToolInvocationStatus.POLICY_DECIDED,
        ToolInvocationStatus.APPROVAL_REQUIRED,
        ToolInvocationStatus.APPROVED,
        ToolInvocationStatus.STARTED,
        ToolInvocationStatus.COMPLETED,
    ]

    deny_journal = InMemoryToolInvocationJournal()
    deny_executor = ToolExecutor(
        _provider(),
        policy=_approval_policy(),
        approval_callback=lambda _invocation: ToolApprovalResult(
            approved=False,
            reason="no",
            continue_batch=False,
            continue_graph=True,
        ),
        journal=deny_journal,
    )

    result = await _run_single_tool_node(deny_executor, tool_name="bash", arguments='{"command": "run"}')

    assert result.tool_observations[0].result.status == "denied"
    assert _journal_statuses(deny_journal, invocation_id) == [
        ToolInvocationStatus.PLANNED,
        ToolInvocationStatus.POLICY_DECIDED,
        ToolInvocationStatus.APPROVAL_REQUIRED,
        ToolInvocationStatus.DENIED,
        ToolInvocationStatus.DENIED,
    ]


@pytest.mark.asyncio
async def test_m2_tool_journal_records_provider_exception_as_failed():
    provider = LocalToolProvider()

    def boom(command: str):
        raise RuntimeError(f"boom {command}")

    provider.register(
        "boom",
        "Raise.",
        {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
        boom,
    )
    journal = InMemoryToolInvocationJournal()
    executor = ToolExecutor(provider, journal=journal)

    result = await _run_single_tool_node(executor, tool_name="boom", arguments='{"command": "now"}')

    invocation_id = build_invocation_id(
        run_id="run-journal",
        step_id="step-tools",
        tool_call_id="call_1",
        batch_index=0,
    )
    assert result.tool_observations[0].result.status == "error"
    assert _journal_statuses(journal, invocation_id) == [
        ToolInvocationStatus.PLANNED,
        ToolInvocationStatus.POLICY_DECIDED,
        ToolInvocationStatus.STARTED,
        ToolInvocationStatus.FAILED,
    ]
    assert journal.get(invocation_id).policy.decision == PolicyDecision.ALLOW


@pytest.mark.asyncio
async def test_m2_tool_journal_does_not_start_invalid_json_arguments():
    journal = InMemoryToolInvocationJournal()
    executor = ToolExecutor(_provider(), journal=journal)

    result = await _run_single_tool_node(executor, arguments="{bad json")

    assert result.tool_observations[0].result.status == "error"
    assert journal.records == {}
