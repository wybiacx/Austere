from __future__ import annotations

import importlib
import os

import pytest

from austere.core.persistence.tool_outputs import ToolOutputStore
from austere.core.resources import AustereResourceResolver
from austere.core.tools.assembly.first_party import FirstPartyToolConfig, build_first_party_provider
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.provider import OutputPersistenceKind, ToolOutputHandling
from austere.core.tools.contracts.result import (
    ToolResult,
    ToolResultOutput,
)
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.journal import (
    InMemoryToolInvocationJournal,
    ToolInvocationRecord,
    build_invocation_id,
)
from austere.core.tools.flow.outcome import ToolAuditKind
from austere.core.tools.providers import (
    RiskLevel,
)
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.web_fetch import _install_fake_web_fetch_client, _web_response

web_fetch_module = importlib.import_module("austere.core.tools.implementations.web.web_fetch")


@pytest.mark.parametrize("tool_name", ["write_file", "update_file"])
def test_full_diff_is_persisted_only_in_display_metadata(tmp_path, tool_name):
    from austere.core.llm.messages import tool_observation_to_llm_message
    from austere.core.persistence.codec import _decode_tool_result, _encode_tool_result
    from austere.core.tools.contracts.observation import ToolObservation
    from austere.core.tools.flow.result_preparer import ToolResultPreparer

    store = ToolOutputStore(tmp_path)
    full = "--- before\n+++ after\n@@ -1 +1 @@\n-" + "x" * 70_000 + "\n+DIFF_TAIL"
    result = ToolResult(status="ok", text="updated", display_diff="bounded preview", full_display_diff=full)
    invocation = ToolInvocation(tool_name, {}, run_id="run-1", node_id="tools")
    context, journal = ToolResultPreparer(store).prepare(invocation, result, invocation_id="call-1")
    for prepared in (context, journal):
        assert prepared.full_display_diff is None
        assert prepared.text == "updated"
        assert prepared.display_diff == "bounded preview"
        assert prepared.output.persisted is None
        metadata = prepared.display_metadata["diff_output"]
        assert metadata["preview_truncated"] is True
        assert not metadata["persist_error"]
        saved = metadata["persisted"]
        assert store.resolve_output_path("run-1", saved["uri"].rsplit("/", 1)[1]).read_text() == full
        encoded = _encode_tool_result(prepared)
        assert "full_display_diff" not in encoded
        restored = _decode_tool_result(encoded)
        assert restored.display_metadata == prepared.display_metadata
        message = tool_observation_to_llm_message(ToolObservation("call-1", tool_name, {}, restored))
        assert "result_output" not in message.metadata
        assert "DIFF_TAIL" not in str(message)
        assert "diff_output" not in str(message)


@pytest.mark.parametrize("available", [False, True])
def test_diff_persistence_failure_keeps_success_and_bounded_preview(tmp_path, monkeypatch, available):
    from austere.core.tools.flow.result_preparer import ToolResultPreparer

    def fail(*args, **kwargs):
        raise OSError("disk unavailable")

    store = ToolOutputStore(tmp_path) if available else None
    monkeypatch.setattr(ToolOutputStore, "write_text", fail)
    result = ToolResult(status="ok", text="updated", display_diff="preview", full_display_diff="complete diff")
    invocation = ToolInvocation("update_file", {}, run_id="run-1", node_id="tools")
    context, journal = ToolResultPreparer(store).prepare(invocation, result, invocation_id="call-1")
    for prepared in (context, journal):
        assert prepared.status == "ok"
        assert prepared.text == "updated"
        assert prepared.display_diff == "preview"
        assert prepared.full_display_diff is None
        assert prepared.display_metadata["diff_output"]["persisted"] is None
        assert prepared.display_metadata["diff_output"]["persist_error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["bash", "shell"])
async def test_executor_persists_long_execution_output_and_returns_readable_truncation(tmp_path, tool_name):
    provider = LocalToolProvider()
    full_output = "\n".join(f"line {index:04d} {'x' * 80}" for index in range(700))
    provider.register(
        tool_name,
        "Run command.",
        {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
        lambda command, explanation, prefix: full_output,
        output_handling=ToolOutputHandling(OutputPersistenceKind.FOREGROUND),
    )
    journal = InMemoryToolInvocationJournal()
    executor = ToolExecutor(
        provider,
        journal=journal,
        output_store=ToolOutputStore(tmp_path / "runs"),
    )
    invocation = ToolInvocation(
        tool_name=tool_name,
        arguments={"command": "long", "explanation": "test", "prefix": "echo"},
        run_id="run_long_output",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )
    invocation_id = build_invocation_id(
        run_id=invocation.run_id,
        step_id=invocation.step_id,
        tool_call_id=invocation.tool_call_id,
        batch_index=0,
    )
    enriched = executor._enrich_invocation(invocation)
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id=invocation.run_id,
            step_id=invocation.step_id,
            node_id=invocation.node_id,
            tool_call_id=invocation.tool_call_id,
            batch_index=0,
            tool_name=invocation.tool_name,
            arguments=invocation.arguments,
            risk=enriched.risk,
            provider=enriched.provider,
        )
    )

    events = []
    outcome = await executor.execute(invocation, invocation_id=invocation_id, audit=events.append)

    assert outcome.result.text.startswith(full_output[:50_000])
    assert "[output truncated for context at 50000 chars" in outcome.result.text
    assert f"Full {tool_name} output saved at:" in outcome.result.text
    assert "austere://tool-output/" in outcome.result.text
    output = outcome.result.output
    assert output.context_truncated is True
    assert output.truncation is not None
    assert output.truncation.continue_read_offset == output.truncation.line
    assert f"Output was truncated around line {output.truncation.line}" in outcome.result.text
    assert f"from offset={output.truncation.line}" in outcome.result.text
    assert "limit appropriate to the task" in outcome.result.text
    assert "limit=200" not in outcome.result.text
    assert output.persisted is not None
    full_path = output.persisted.path
    full_uri = output.persisted.uri
    assert full_uri.startswith(f"austere://tool-output/{tool_name}-output-")
    assert len(os.path.basename(full_path)) == len(f"{tool_name}-output-") + 12 + len(".txt")
    assert full_path not in outcome.result.text
    assert os.path.exists(full_path)
    assert open(full_path, encoding="utf-8").read() == full_output
    record = journal.get(invocation_id)
    assert record is not None
    assert record.result is not None
    assert record.result.text == outcome.result.text
    assert record.result.output.persisted is not None
    assert record.result.output.persisted.sha256 == output.persisted.sha256
    assert record.result.data is None
    invocation_completed = next(event for event in events if event.kind == ToolAuditKind.TOOL_INVOCATION_COMPLETED)
    call_completed = next(event for event in events if event.kind == ToolAuditKind.TOOL_CALL_COMPLETED)
    assert invocation_completed.payload["output"]["persisted"]["uri"] == full_uri
    assert invocation_completed.payload["output"]["persisted"]["path"] == full_path
    assert call_completed.payload["output"]["persisted"]["uri"] == full_uri
    assert call_completed.payload["output"]["persisted"]["path"] == full_path


@pytest.mark.asyncio
async def test_executor_persists_legacy_truncated_web_fetch_content_for_read_file(tmp_path, monkeypatch):
    full_content = "\n".join(f"line {index:03d} {'z' * 20}" for index in range(1, 40))
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: _web_response(
            method,
            url,
            headers={"content-type": "text/plain"},
            content=full_content.encode(),
        ),
    )
    provider = LocalToolProvider()
    provider.register(
        "web_fetch",
        "Fetch URL.",
        {"type": "object", "properties": {"url": {"type": "string"}, "max_chars": {"type": "integer"}}},
        web_fetch_module.fetch_text,
        risk=RiskLevel.NETWORK,
        output_handling=ToolOutputHandling(OutputPersistenceKind.WEB_FETCH),
    )
    journal = InMemoryToolInvocationJournal()
    output_store = ToolOutputStore(tmp_path / "runs")
    executor = ToolExecutor(provider, journal=journal, output_store=output_store)
    invocation = ToolInvocation(
        tool_name="web_fetch",
        arguments={"url": "https://example.com/long", "max_chars": 50},
        run_id="run_web_fetch_output",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )
    invocation_id = build_invocation_id(
        run_id=invocation.run_id,
        step_id=invocation.step_id,
        tool_call_id=invocation.tool_call_id,
        batch_index=0,
    )
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id=invocation.run_id,
            step_id=invocation.step_id,
            node_id=invocation.node_id,
            tool_call_id=invocation.tool_call_id,
            batch_index=0,
            tool_name=invocation.tool_name,
            arguments=invocation.arguments,
        )
    )

    outcome = await executor.execute(invocation, invocation_id=invocation_id)

    assert "Content-Truncated: true" in outcome.result.text
    assert "\n\n[Truncation]\n" in outcome.result.text
    assert "Full web_fetch content saved at: austere://tool-output/web-fetch-output-" in outcome.result.text
    assert "Content was truncated around line" in outcome.result.text
    output = outcome.result.output
    assert output.context_truncated is True
    assert output.truncation is not None
    assert output.truncation.continue_read_offset == output.truncation.line
    assert output.persisted is not None
    full_path = output.persisted.path
    full_uri = output.persisted.uri
    assert full_uri.startswith("austere://tool-output/web-fetch-output-")
    assert full_path not in outcome.result.text
    stored_text = open(full_path, encoding="utf-8").read()
    assert stored_text == full_content
    assert "[Fetch]" not in stored_text
    record = journal.get(invocation_id)
    assert record is not None
    assert record.result is not None
    assert record.result.output.full_text is None
    assert record.result.data is None

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=output_store,
        current_run_id=lambda: invocation.run_id,
    )
    filesystem_provider = build_first_party_provider(
        FirstPartyToolConfig(tool_mode="host", workspace=[str(workspace)], resource_resolver=resolver)
    )
    read_result = await filesystem_provider.invoke(
        "read_file",
        {"file_path": full_uri, "offset": output.truncation.continue_read_offset, "limit": 2},
    )
    expected_line = full_content.splitlines()[output.truncation.continue_read_offset - 1]
    assert expected_line in read_result.text


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["bash_output", "shell_output"])
async def test_executor_persists_long_background_output_chunk_without_status_header(tmp_path, tool_name):
    provider = LocalToolProvider()
    full_output = "\n".join(f"bg line {index:04d} {'y' * 80}" for index in range(700))
    provider.register(
        tool_name,
        "Read background output.",
        {"type": "object", "properties": {"task_id": {"type": "string"}}, "required": ["task_id"]},
        lambda task_id: ToolResult(
            status="ok",
            text=f"status: running\noutput:\n{full_output}",
            data={"background_status": "running", "output": full_output},
            output=ToolResultOutput(full_text=full_output, background_status="running"),
        ),
        output_handling=ToolOutputHandling(OutputPersistenceKind.BACKGROUND),
    )
    journal = InMemoryToolInvocationJournal()
    executor = ToolExecutor(provider, journal=journal, output_store=ToolOutputStore(tmp_path / "runs"))
    invocation = ToolInvocation(
        tool_name=tool_name,
        arguments={"task_id": "task-1"},
        run_id="run_long_background_output",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )
    invocation_id = build_invocation_id(
        run_id=invocation.run_id,
        step_id=invocation.step_id,
        tool_call_id=invocation.tool_call_id,
        batch_index=0,
    )
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id=invocation.run_id,
            step_id=invocation.step_id,
            node_id=invocation.node_id,
            tool_call_id=invocation.tool_call_id,
            batch_index=0,
            tool_name=invocation.tool_name,
            arguments=invocation.arguments,
        )
    )

    outcome = await executor.execute(invocation, invocation_id=invocation_id)

    assert outcome.result.text.startswith("status: running\noutput:\n" + full_output[:50_000])
    assert f"Full {tool_name} output saved at:" in outcome.result.text
    assert "austere://tool-output/" in outcome.result.text
    output = outcome.result.output
    assert output.background_status == "running"
    assert output.context_truncated is True
    assert output.full_text is None
    assert output.persisted is not None
    full_path = output.persisted.path
    full_uri = output.persisted.uri
    assert full_uri.startswith(f"austere://tool-output/{tool_name.replace('_', '-')}-")
    assert len(os.path.basename(full_path)) == len(f"{tool_name.replace('_', '-')}-") + 12 + len(".txt")
    assert full_path not in outcome.result.text
    assert open(full_path, encoding="utf-8").read() == full_output
    assert not open(full_path, encoding="utf-8").read().startswith("status:")
    record = journal.get(invocation_id)
    assert record is not None
    assert record.result is not None
    assert record.result.data is None
    assert record.result.output.full_text is None


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["bash_output", "shell_output"])
async def test_executor_keeps_short_background_output_status_first_without_persisting(tmp_path, tool_name):
    provider = LocalToolProvider()
    output = "short output\n"
    provider.register(
        tool_name,
        "Read background output.",
        {"type": "object", "properties": {"task_id": {"type": "string"}}, "required": ["task_id"]},
        lambda task_id: ToolResult(
            status="ok",
            text=f"status: exited with code 0\noutput:\n{output}",
            data={"background_status": "exited with code 0", "output": output},
            output=ToolResultOutput(full_text=output, background_status="exited with code 0"),
        ),
        output_handling=ToolOutputHandling(OutputPersistenceKind.BACKGROUND),
    )
    executor = ToolExecutor(provider, output_store=ToolOutputStore(tmp_path / "runs"))
    invocation = ToolInvocation(
        tool_name=tool_name,
        arguments={"task_id": "task-1"},
        run_id="run_short_background_output",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )

    outcome = await executor.execute(invocation, invocation_id="run_short_background_output:step_1:call_1:1")

    assert outcome.result.text == f"status: exited with code 0\noutput:\n{output}"
    assert outcome.result.output.background_status == "exited with code 0"
    assert outcome.result.output.full_text is None
    assert outcome.result.output.context_truncated is False
    assert outcome.result.output.persisted is None
    assert not (tmp_path / "runs" / invocation.run_id / "tool_outputs").exists()
