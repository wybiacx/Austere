from __future__ import annotations

import asyncio
import threading

import pytest

from austere.core.tools import ToolApprovalResult
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.provider import ToolCategory
from austere.core.tools.contracts.result import (
    ToolResult,
)
from austere.core.tools.flow.execution_context import (
    bound_live_output,
    emit_tool_output_delta,
)
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.outcome import ToolAuditKind
from austere.core.tools.flow.policy import (
    ApprovalMode,
)
from austere.core.tools.providers import (
    RiskLevel,
    ToolDefinition,
)
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.tool_execution import _provider
from tests.helpers.tool_policies import _approval_policy, _writes_and_runs_policy


@pytest.mark.asyncio
async def test_executor_streams_tool_output_delta_with_invocation_identity():
    def streaming_tool() -> str:
        emit_tool_output_delta("stdout", "one\n")
        emit_tool_output_delta("stderr", "two\n")
        return "done"

    provider = LocalToolProvider()
    provider.register("streaming_tool", "Stream output.", {"type": "object", "properties": {}}, streaming_tool)
    executor = ToolExecutor(provider)
    invocation = ToolInvocation(
        tool_name="streaming_tool",
        arguments={},
        run_id="run_stream",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )
    events = []

    outcome = await executor.execute(invocation, invocation_id="invocation_1", audit=events.append)

    deltas = [event for event in events if event.kind == ToolAuditKind.TOOL_OUTPUT_DELTA]
    assert outcome.result.text == "done"
    assert [event.payload["sequence"] for event in deltas] == [1, 2]
    assert [event.payload["stream"] for event in deltas] == ["stdout", "stderr"]
    assert [event.payload["text"] for event in deltas] == ["one\n", "two\n"]
    assert all(event.payload["name"] == "streaming_tool" for event in deltas)
    assert all(event.payload["tool_call_id"] == "call_1" for event in deltas)
    assert all(event.payload["invocation_id"] == "invocation_1" for event in deltas)
    assert all("omitted_chars" not in event.payload for event in deltas)


def test_bound_live_output_keeps_a_tail_starting_at_a_line():
    assert bound_live_output("short\n", 10) == ("short\n", 0, 0)
    text = "aaaa\nbbbb\ncccc\n"
    # Cutting 5 characters lands right after a newline: nothing extra dropped.
    assert bound_live_output(text, 10) == ("bbbb\ncccc\n", 5, 1)
    # A cut inside "bbbb" moves forward to the next line start.
    assert bound_live_output(text, 8) == ("cccc\n", 10, 2)
    # One long line has no boundary to align to; keep the exact tail.
    assert bound_live_output("x" * 20, 6) == ("x" * 6, 14, 0)
    # A newline only at the very end would keep nothing; keep the exact tail.
    assert bound_live_output("y" * 20 + "\n", 6) == ("y" * 5 + "\n", 15, 0)


@pytest.mark.asyncio
async def test_executor_bounds_one_oversized_output_delta(monkeypatch):
    monkeypatch.setattr("austere.core.tools.flow.execution_context.LIVE_OUTPUT_DELTA_MAX_CHARS", 25)
    produced = "".join(f"line {index:02d}\n" for index in range(10))

    def streaming_tool() -> str:
        emit_tool_output_delta("stdout", produced)
        return "done"

    provider = LocalToolProvider()
    provider.register("streaming_tool", "Stream output.", {"type": "object", "properties": {}}, streaming_tool)
    invocation = ToolInvocation(
        tool_name="streaming_tool",
        arguments={},
        run_id="run_stream",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )
    events = []

    await ToolExecutor(provider).execute(invocation, invocation_id="invocation_1", audit=events.append)

    [delta] = [event.payload for event in events if event.kind == ToolAuditKind.TOOL_OUTPUT_DELTA]
    assert delta["text"] == "line 07\nline 08\nline 09\n"
    assert (delta["omitted_chars"], delta["omitted_lines"]) == (56, 7)
    assert len(delta["text"]) + delta["omitted_chars"] == len(produced)


@pytest.mark.asyncio
async def test_executor_ignores_tool_output_delta_audit_failure():
    def streaming_tool() -> str:
        emit_tool_output_delta("stdout", "one\n")
        return "done"

    provider = LocalToolProvider()
    provider.register("streaming_tool", "Stream output.", {"type": "object", "properties": {}}, streaming_tool)
    executor = ToolExecutor(provider)
    invocation = ToolInvocation(
        tool_name="streaming_tool",
        arguments={},
        run_id="run_stream",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )
    events = []

    def audit(event):
        if event.kind == ToolAuditKind.TOOL_OUTPUT_DELTA:
            raise RuntimeError("callback failure")
        events.append(event)

    outcome = await executor.execute(invocation, invocation_id="invocation_1", audit=audit)

    assert outcome.result.text == "done"
    assert outcome.result.status == "ok"
    assert ToolAuditKind.TOOL_INVOCATION_COMPLETED in {event.kind for event in events}
    assert ToolAuditKind.TOOL_CALL_COMPLETED in {event.kind for event in events}


@pytest.mark.asyncio
async def test_executor_dispatches_tool_output_delta_on_event_loop_thread():
    worker_thread_ids = []

    def streaming_tool() -> str:
        worker_thread_ids.append(threading.get_ident())
        emit_tool_output_delta("stdout", "one\n")
        return "done"

    provider = LocalToolProvider()
    provider.register("streaming_tool", "Stream output.", {"type": "object", "properties": {}}, streaming_tool)
    executor = ToolExecutor(provider)
    invocation = ToolInvocation(
        tool_name="streaming_tool",
        arguments={},
        run_id="run_stream",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )
    loop_thread_id = threading.get_ident()
    delta_thread_ids = []

    def audit(event):
        if event.kind == ToolAuditKind.TOOL_OUTPUT_DELTA:
            delta_thread_ids.append(threading.get_ident())

    outcome = await executor.execute(invocation, invocation_id="invocation_1", audit=audit)

    assert outcome.result.text == "done"
    assert worker_thread_ids and worker_thread_ids[0] != loop_thread_id
    assert delta_thread_ids == [loop_thread_id]


@pytest.mark.asyncio
async def test_executor_drops_tool_output_delta_after_cancellation():
    first_emitted = threading.Event()
    release_second = threading.Event()
    worker_done = threading.Event()

    def streaming_tool() -> str:
        emit_tool_output_delta("stdout", "before\n")
        first_emitted.set()
        release_second.wait(timeout=5)
        emit_tool_output_delta("stdout", "after\n")
        worker_done.set()
        return "done"

    provider = LocalToolProvider()
    provider.register("streaming_tool", "Stream output.", {"type": "object", "properties": {}}, streaming_tool)
    executor = ToolExecutor(provider)
    invocation = ToolInvocation(
        tool_name="streaming_tool",
        arguments={},
        run_id="run_stream",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )
    events = []

    task = asyncio.create_task(executor.execute(invocation, invocation_id="invocation_1", audit=events.append))
    assert await asyncio.to_thread(first_emitted.wait, 5)
    await asyncio.sleep(0)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    release_second.set()
    assert await asyncio.to_thread(worker_done.wait, 5)
    await asyncio.sleep(0.05)

    deltas = [event for event in events if event.kind == ToolAuditKind.TOOL_OUTPUT_DELTA]
    assert [event.payload["text"] for event in deltas] == ["before\n"]


@pytest.mark.asyncio
async def test_executor_accepts_provider_without_optional_preview_or_preflight():
    class MinimalProvider:
        def list(self) -> list[ToolDefinition]:
            return [
                ToolDefinition(
                    name="minimal",
                    description="Minimal tool.",
                    schema={"type": "object", "properties": {}},
                    risk=RiskLevel.SAFE,
                    provider="minimal",
                )
            ]

        async def invoke(self, name: str, arguments: dict) -> ToolResult:
            return ToolResult(status="ok", text=f"{name}:{arguments}")

    outcome = await ToolExecutor(MinimalProvider()).execute(
        ToolInvocation(tool_name="minimal", arguments={}, run_id="run_minimal", node_id="tools")
    )

    assert outcome.result.status == "ok"
    assert outcome.result.text == "minimal:{}"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("execution_sandboxed", "arguments", "expected"),
    [
        (True, {"command": "echo hi"}, True),
        (True, {"command": "echo hi", "sandbox": False}, False),
        (False, {"command": "echo hi"}, False),
    ],
)
async def test_executor_attaches_actual_sandbox_state_to_shell_approval(execution_sandboxed, arguments, expected):
    provider = LocalToolProvider(provider_name="first_party")
    provider.register(
        "bash",
        "Run a command.",
        {"type": "object", "properties": {"command": {"type": "string"}}},
        lambda command, sandbox=True: f"ran {command}",
        risk=RiskLevel.RUNS_CODE,
        category=ToolCategory.EXECUTION,
    )
    approvals = []

    async def approve(invocation):
        approvals.append(invocation)
        return ToolApprovalResult(approved=True, continue_batch=True, continue_graph=True)

    executor = ToolExecutor(
        provider,
        policy=_approval_policy(),
        approval_callback=approve,
        execution_sandboxed=execution_sandboxed,
    )

    await executor.execute(ToolInvocation(tool_name="bash", arguments=arguments, run_id="run", node_id="tools"))

    assert len(approvals) == 1
    assert approvals[0].execution_sandboxed is expected


@pytest.mark.asyncio
async def test_executor_leaves_non_first_party_sandbox_state_unknown():
    approvals = []

    async def approve(invocation):
        approvals.append(invocation)
        return ToolApprovalResult(approved=True, continue_batch=True, continue_graph=True)

    executor = ToolExecutor(
        _provider(),
        policy=_approval_policy(),
        approval_callback=approve,
        execution_sandboxed=True,
    )

    await executor.execute(
        ToolInvocation(tool_name="bash", arguments={"command": "echo hi"}, run_id="run", node_id="tools")
    )

    assert len(approvals) == 1
    assert approvals[0].execution_sandboxed is None


@pytest.mark.asyncio
async def test_m2_auto_edits_approval_mode_auto_approves_filesystem_writes():
    provider = LocalToolProvider()
    provider.register(
        "write_file",
        "Write a file.",
        {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
            },
            "required": ["path", "content"],
        },
        lambda path, content: f"wrote {path}: {content}",
        risk=RiskLevel.WRITES_FS,
    )
    approvals = []
    executor = ToolExecutor(
        provider,
        policy=_writes_and_runs_policy(approval_mode=ApprovalMode.AUTO_EDITS),
        approval_callback=lambda inv: approvals.append(inv) or False,
    )

    outcome = await executor.execute(
        ToolInvocation(
            tool_name="write_file",
            arguments={"path": "x.py", "content": "print(1)"},
            run_id="run-fs-auto",
            node_id="tools",
        )
    )

    assert approvals == []
    assert outcome.result.status == "ok"
    assert outcome.result.text == "wrote x.py: print(1)"
    event_kinds = {event.kind for event in outcome.events}
    assert ToolAuditKind.APPROVAL_REQUIRED not in event_kinds
    policy_event = next(event for event in outcome.events if event.kind == ToolAuditKind.POLICY_DECIDED)
    assert policy_event.payload["auto_approved"] is True
    assert policy_event.payload["approval_mode"] == "auto_edits"


@pytest.mark.asyncio
async def test_m2_auto_edits_approval_mode_still_requires_code_execution_approval():
    approvals = []
    executor = ToolExecutor(
        _provider(),
        policy=_writes_and_runs_policy(approval_mode=ApprovalMode.AUTO_EDITS),
        approval_callback=lambda inv: approvals.append(inv) or False,
    )

    outcome = await executor.execute(
        ToolInvocation(
            tool_name="bash",
            arguments={"command": "echo hi"},
            run_id="run-fs-auto",
            node_id="tools",
        )
    )

    assert [approval.tool_name for approval in approvals] == ["bash"]
    assert approvals[0].risk == RiskLevel.RUNS_CODE
    assert outcome.result.status == "denied"
    event_kinds = {event.kind for event in outcome.events}
    assert ToolAuditKind.APPROVAL_REQUIRED in event_kinds
    policy_event = next(event for event in outcome.events if event.kind == ToolAuditKind.POLICY_DECIDED)
    assert policy_event.payload["auto_approved"] is False
    assert policy_event.payload["approval_mode"] == "auto_edits"
