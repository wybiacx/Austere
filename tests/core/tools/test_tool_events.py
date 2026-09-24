from __future__ import annotations

import pytest

from austere.core.runtime.event import EventKind
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.result import (
    PersistedToolOutput,
    ToolResult,
    ToolResultOutput,
)
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.outcome import ToolAuditKind
from austere.core.tools.flow.policy import (
    PolicyDecision,
    PolicyRule,
    PolicySet,
)
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.tool_execution import _provider


@pytest.mark.asyncio
async def test_m2_tool_completed_event_preserves_arguments_for_tui_rendering():
    executor = ToolExecutor(_provider())
    events = []

    await executor.execute(
        ToolInvocation(
            tool_name="echo",
            arguments={"command": "hello"},
            run_id="run-1",
            node_id="tools",
        ),
        audit=events.append,
    )

    completed = [event for event in events if event.kind.value == EventKind.TOOL_CALL_COMPLETED.value]
    assert completed
    assert completed[-1].payload["arguments"] == {"command": "hello"}
    assert completed[-1].payload["display_arguments"] == {"command": "hello"}


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["ok", "error"])
async def test_completed_event_preserves_provider_duration(status):
    provider = LocalToolProvider()
    provider.register(
        "measured",
        "Return a measured result.",
        {"type": "object", "properties": {}},
        lambda: ToolResult(status=status, text="result", duration_ms=912),
    )
    events = []
    await ToolExecutor(provider).execute(
        ToolInvocation(tool_name="measured", arguments={}, run_id="duration", node_id="tools"),
        audit=events.append,
    )
    completed = next(event for event in events if event.kind == ToolAuditKind.TOOL_CALL_COMPLETED)
    assert completed.payload["duration_ms"] == 912
    assert completed.payload["status"] == status


def test_executor_display_arguments_maps_paths_without_mutating(tmp_path):
    original = {"file_path": str(tmp_path / "out.txt"), "content": "body"}
    executor = ToolExecutor(
        _provider(),
        display_path_mapper=lambda path: "austere://tool-output/out.txt" if path == original["file_path"] else None,
    )

    display = executor.display_arguments("write_file", original)

    assert display == {"file_path": "austere://tool-output/out.txt", "content": "body"}
    assert original == {"file_path": str(tmp_path / "out.txt"), "content": "body"}


@pytest.mark.asyncio
async def test_tool_events_include_display_arguments_and_metadata(tmp_path):
    output_path = str(tmp_path / "output.txt")
    provider = LocalToolProvider()
    provider.register(
        "read_file",
        "Read file.",
        {"type": "object", "properties": {"file_path": {"type": "string"}}},
        lambda file_path: ToolResult(
            status="ok",
            text="contents",
            output=ToolResultOutput(
                persisted=PersistedToolOutput(
                    path=output_path,
                    uri="austere://tool-output/output.txt",
                    chars=8,
                    sha256="",
                )
            ),
        ),
    )
    executor = ToolExecutor(
        provider,
        display_path_mapper=lambda path: "austere://tool-output/output.txt" if path == output_path else None,
    )
    events = []

    await executor.execute(
        ToolInvocation(
            tool_name="read_file",
            arguments={"file_path": output_path},
            run_id="run-display",
            node_id="tools",
            step_id="step-display",
            tool_call_id="call-display",
        ),
        audit=events.append,
    )

    invocation_completed = next(event for event in events if event.kind == ToolAuditKind.TOOL_INVOCATION_COMPLETED)
    call_completed = next(event for event in events if event.kind == ToolAuditKind.TOOL_CALL_COMPLETED)
    assert call_completed.payload["arguments"] == {"file_path": output_path}
    assert call_completed.payload["display_arguments"] == {"file_path": "austere://tool-output/output.txt"}
    assert invocation_completed.payload["output"]["persisted"]["path"] == output_path
    assert call_completed.payload["output"]["persisted"]["path"] == output_path


@pytest.mark.asyncio
async def test_denied_tool_event_includes_display_arguments(tmp_path):
    output_path = str(tmp_path / "output.txt")
    policy = PolicySet(
        [
            PolicyRule(
                decision=PolicyDecision.DENY,
                tool_names=frozenset({"read_file"}),
                reason="blocked",
                name="deny_read_file",
            )
        ]
    )
    executor = ToolExecutor(
        _provider(),
        policy=policy,
        display_path_mapper=lambda path: "austere://tool-output/output.txt" if path == output_path else None,
    )
    events = []

    await executor.execute(
        ToolInvocation(
            tool_name="read_file",
            arguments={"file_path": output_path},
            run_id="run-display",
            node_id="tools",
            step_id="step-display",
            tool_call_id="call-display",
        ),
        audit=events.append,
    )

    denied = next(event for event in events if event.kind == ToolAuditKind.TOOL_DENIED)
    policy_decided = next(event for event in events if event.kind == ToolAuditKind.POLICY_DECIDED)
    assert denied.payload["arguments"] == {"file_path": output_path}
    assert denied.payload["display_arguments"] == {"file_path": "austere://tool-output/output.txt"}
    assert policy_decided.payload["rule"] == "deny_read_file"


@pytest.mark.asyncio
async def test_executor_carries_display_diff_on_completed_event():
    # The diff-less update_file result carries its diff on result.display_diff;
    # the executor mirrors it onto the completed event so live/replay render it.
    diff = "--- x.py\n+++ x.py\n@@ -1 +1 @@\n-old\n+new"
    provider = LocalToolProvider()
    provider.register(
        "update_file",
        "Update.",
        {"type": "object", "properties": {}},
        lambda: ToolResult(status="ok", text="Successfully updated x.py: 3 -> 3 chars", display_diff=diff),
    )
    executor = ToolExecutor(provider)
    invocation = ToolInvocation(
        tool_name="update_file",
        arguments={},
        run_id="run_update",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )
    events: list = []

    outcome = await executor.execute(invocation, invocation_id="invocation_1", audit=events.append)

    assert outcome.result.text == "Successfully updated x.py: 3 -> 3 chars"
    completed = [event for event in events if event.kind == ToolAuditKind.TOOL_CALL_COMPLETED]
    assert len(completed) == 1
    assert completed[0].payload["display_diff"] == diff
    assert "---" not in completed[0].payload["text"]
