from __future__ import annotations

import pytest

from austere.app.runtime import AgentRuntimeV2
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.instructions import InstructionBundle
from austere.core.persistence import (
    SQLiteRunStore,
    SQLiteToolInvocationJournal,
    snapshot_run,
)
from austere.core.runtime.event import EventKind
from austere.core.runtime.run import Run
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.provider import RiskLevel
from austere.core.tools.contracts.result import ToolResult, ToolTerminationKind
from austere.core.tools.flow.journal import ToolInvocationRecord, ToolInvocationStatus
from tests.helpers.runtime_recovery import _runtime_for_sqlite_journal, _save_pending_tool_run


@pytest.mark.parametrize(
    "raw, expected",
    [
        ('{"command": "test"}', {"command": "test"}),
        ("[]", []),
        ("42", 42),
        ('"text"', "text"),
        ("true", True),
        ("null", None),
        ("", {}),
        ("invalid", {"_raw": "invalid"}),
    ],
)
def test_recovery_argument_comparison_preserves_json_values(raw, expected):
    from austere.app.runtime.recovery import _record_matches_pending_tool_call, _tool_call_arguments

    call = ToolCall(id="call", name="test", arguments=raw)
    decoded = _tool_call_arguments(call)
    assert decoded == expected
    assert type(decoded) is type(expected)
    record = ToolInvocationRecord(
        invocation_id="invocation",
        run_id="run",
        step_id="step",
        node_id="tools",
        tool_call_id=call.id,
        batch_index=0,
        tool_name=call.name,
        arguments=expected if isinstance(expected, dict) else {},
    )
    assert _record_matches_pending_tool_call(record, call) is isinstance(expected, dict)


def test_runtime_load_marks_started_tool_invocation_unknown_and_clears_pending(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    _save_pending_tool_run(store, "run_unknown")
    journal = SQLiteToolInvocationJournal(store.db_path)
    invocation_id = "run_unknown:step_tools:call_1:1"
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id="run_unknown",
            step_id="step_tools",
            node_id="tools",
            tool_call_id="call_1",
            batch_index=0,
            tool_name="bash",
            arguments={"command": "touch x"},
            risk=RiskLevel.RUNS_CODE,
            provider="local",
        )
    )
    journal.record_started(invocation_id)

    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    runtime.load_run("run_unknown")

    restored = runtime.tool_journal.get(invocation_id)
    assert restored.status == ToolInvocationStatus.UNKNOWN_AFTER_CRASH
    assert runtime.run.state.pending_tool_calls == []
    tool_items = list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT))
    assert len(tool_items) == 1
    observation = tool_items[0].content
    assert observation.tool_call_id == "call_1"
    assert observation.result.status == "error"
    assert "may have executed" in observation.result.text
    unknown_event = next(event for event in runtime.run.events if event.kind == EventKind.TOOL_INVOCATION_UNKNOWN)
    # The durable event carries only the minimal identifier (the command), so
    # recovery can name the affected target without persisting full arguments.
    assert unknown_event.payload.get("arguments") == {"command": "touch x"}


def test_unknown_event_arguments_keeps_only_minimal_identifier():
    from austere.app.runtime.recovery import _unknown_event_arguments

    # Write payloads are stripped to the target path — content never persisted.
    assert _unknown_event_arguments({"file_path": "a.py", "content": "x" * 10_000}) == {"file_path": "a.py"}
    assert _unknown_event_arguments({"file_path": "a.py", "old_string": "y" * 10_000, "new_string": "z" * 10_000}) == {
        "file_path": "a.py"
    }
    # Commands are normalized and truncated for display.
    assert _unknown_event_arguments({"command": "  make    test  "}) == {"command": "make test"}
    assert _unknown_event_arguments({"command": "a" * 200}) == {"command": "a" * 80}
    # Nothing identifying → empty payload, not an error.
    assert _unknown_event_arguments({"expression": "2+2"}) == {}


def test_runtime_load_uses_file_tool_invocation_journal_for_file_run_store(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    run = Run(id="run_file_runtime", history=HistoryStore())
    run.state.current_node = "tools"
    run.state.pending_tool_calls = [ToolCall(id="call_1", name="bash", arguments='{"command": "touch x"}')]
    store.save(snapshot_run(run, graph_name="plannable_react"))
    journal = SQLiteToolInvocationJournal(tmp_path / "runs")
    invocation_id = "run_file_runtime:step_tools:call_1:1"
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id="run_file_runtime",
            step_id="step_tools",
            node_id="tools",
            tool_call_id="call_1",
            batch_index=0,
            tool_name="bash",
            arguments={"command": "touch x"},
            risk=RiskLevel.RUNS_CODE,
            provider="local",
        )
    )
    journal.record_started(invocation_id)

    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instructions=InstructionBundle(),
        run_store_path=tmp_path / "runs",
        run_store=store,
    )
    runtime.load_run("run_file_runtime")

    assert isinstance(runtime.tool_journal, SQLiteToolInvocationJournal)
    assert runtime.run.state.pending_tool_calls == []
    restored = runtime.tool_journal.get(invocation_id)
    assert restored.status == ToolInvocationStatus.UNKNOWN_AFTER_CRASH
    tool_items = list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT))
    assert len(tool_items) == 1
    assert tool_items[0].content.result.termination is not None
    assert tool_items[0].content.result.termination.kind == ToolTerminationKind.UNKNOWN_AFTER_CRASH


def test_runtime_load_recovers_completed_journal_result_missing_from_memory(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    _save_pending_tool_run(store, "run_completed")
    journal = SQLiteToolInvocationJournal(store.db_path)
    invocation_id = "run_completed:step_tools:call_1:1"
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id="run_completed",
            step_id="step_tools",
            node_id="tools",
            tool_call_id="call_1",
            batch_index=0,
            tool_name="bash",
            arguments={"command": "touch x"},
            risk=RiskLevel.RUNS_CODE,
            provider="local",
        )
    )
    journal.record_started(invocation_id)
    journal.record_finished(invocation_id, ToolResult(status="ok", text="created"))

    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    runtime.load_run("run_completed")

    assert runtime.run.state.pending_tool_calls == []
    tool_items = list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT))
    assert len(tool_items) == 1
    observation = tool_items[0].content
    assert observation.result.status == "ok"
    assert observation.result.text == "created"
    assert tool_items[0].metadata.recovered_from_journal is True


def test_runtime_load_keeps_planned_unstarted_invocation_pending(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    _save_pending_tool_run(store, "run_planned")
    journal = SQLiteToolInvocationJournal(store.db_path)
    invocation_id = "run_planned:step_tools:call_1:1"
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id="run_planned",
            step_id="step_tools",
            node_id="tools",
            tool_call_id="call_1",
            batch_index=0,
            tool_name="bash",
            arguments={"command": "touch x"},
            risk=RiskLevel.RUNS_CODE,
            provider="local",
        )
    )

    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    runtime.load_run("run_planned")

    assert [call.id for call in runtime.run.state.pending_tool_calls] == ["call_1"]
    assert list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT)) == []


def test_runtime_load_stores_recovered_image_artifacts_and_resolution_survives(tmp_path):
    # A recovered image observation must land its artifact in run.artifacts
    # exactly like the engine's node boundary does — otherwise the projection
    # mints an ImageBlock whose artifact resolves to nothing and every
    # following LLM request degrades it even though the source file is fine.
    from austere.core.artifacts import Artifact
    from austere.core.llm.attachment_resolution import resolve_artifact_images_for_llm
    from austere.core.llm.messages import ImageBlock, tool_observation_to_llm_message

    image_path = tmp_path / "shot.png"
    image_path.write_bytes(b"png bytes")
    store = SQLiteRunStore(tmp_path / "runs")
    _save_pending_tool_run(store, "run_image")
    journal = SQLiteToolInvocationJournal(store.db_path)
    invocation_id = "run_image:step_tools:call_1:1"
    journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id="run_image",
            step_id="step_tools",
            node_id="tools",
            tool_call_id="call_1",
            batch_index=0,
            tool_name="read_file",
            arguments={"file_path": str(image_path)},
            risk=RiskLevel.READS_FS,
            provider="local",
        )
    )
    journal.record_started(invocation_id)
    journal.record_finished(
        invocation_id,
        ToolResult(
            status="ok",
            text="Read image file: shot.png",
            artifacts=[
                Artifact(
                    name="shot.png",
                    kind="image",
                    mime_type="image/png",
                    content=b"png bytes",
                    metadata={"source": "read_file", "size_bytes": 9, "local_path": str(image_path)},
                )
            ],
        ),
    )

    runtime = _runtime_for_sqlite_journal(tmp_path, store)
    runtime.load_run("run_image")

    [tool_item] = runtime.history.items(kind=HistoryItemKind.TOOL_RESULT)
    observation = tool_item.content
    [ref] = observation.result.artifacts
    # The observation carries a ref and the store holds the artifact with its
    # bytes REHYDRATED from local_path at load (the journal copy is
    # content-exempt). A content-less store copy would re-read the current
    # file on every request — new pixels under the old observation text.
    assert type(ref).__name__ == "ArtifactRef"
    stored = runtime.run.artifacts.get(ref.id)
    assert stored is not None
    assert stored.content == b"png bytes"
    assert list(runtime.history.items(kind=HistoryItemKind.ARTIFACT))

    message = tool_observation_to_llm_message(observation)
    [resolved] = resolve_artifact_images_for_llm([message], runtime.run.artifacts)
    image_block = next(block for block in resolved.tool_result.content if isinstance(block, ImageBlock))
    assert image_block.source == "base64"

    # Rehydration makes the store copy self-sufficient: the source file going
    # away after load must not degrade anything.
    image_path.unlink()
    [resolved_again] = resolve_artifact_images_for_llm([message], runtime.run.artifacts)
    image_block = next(block for block in resolved_again.tool_result.content if isinstance(block, ImageBlock))
    assert image_block.source == "base64"


def test_runtime_load_degrades_recovered_image_artifact_when_source_file_diverged(tmp_path):
    # The size-verified rehydration path: a source file that changed (or
    # vanished) between the journal write and the load must NOT be read back —
    # that would ship new pixels under an observation whose text describes the
    # original read. The local_path fallback is dropped instead, so send-time
    # materialization degrades to the honest unavailable marker.
    from austere.core.artifacts import Artifact
    from austere.core.llm.attachment_resolution import resolve_artifact_images_for_llm
    from austere.core.llm.messages import ImageBlock, TextBlock, tool_observation_to_llm_message

    for run_id, mutate in (
        ("run_image_changed", lambda path: path.write_bytes(b"regenerated screenshot")),
        ("run_image_deleted", lambda path: path.unlink()),
    ):
        image_path = tmp_path / f"{run_id}.png"
        image_path.write_bytes(b"png bytes")
        store = SQLiteRunStore(tmp_path / f"runs_{run_id}")
        _save_pending_tool_run(store, run_id)
        journal = SQLiteToolInvocationJournal(store.db_path)
        invocation_id = f"{run_id}:step_tools:call_1:1"
        journal.record_planned(
            ToolInvocationRecord(
                invocation_id=invocation_id,
                run_id=run_id,
                step_id="step_tools",
                node_id="tools",
                tool_call_id="call_1",
                batch_index=0,
                tool_name="read_file",
                arguments={"file_path": str(image_path)},
                risk=RiskLevel.READS_FS,
                provider="local",
            )
        )
        journal.record_started(invocation_id)
        journal.record_finished(
            invocation_id,
            ToolResult(
                status="ok",
                text="Read image file: shot.png",
                artifacts=[
                    Artifact(
                        name="shot.png",
                        kind="image",
                        mime_type="image/png",
                        content=b"png bytes",
                        metadata={"source": "read_file", "size_bytes": 9, "local_path": str(image_path)},
                    )
                ],
            ),
        )
        mutate(image_path)

        runtime = _runtime_for_sqlite_journal(tmp_path, store)
        runtime.load_run(run_id)

        [tool_item] = runtime.history.items(kind=HistoryItemKind.TOOL_RESULT)
        observation = tool_item.content
        [ref] = observation.result.artifacts
        stored = runtime.run.artifacts.get(ref.id)
        assert stored is not None
        assert stored.content is None
        assert "local_path" not in stored.metadata, run_id

        message = tool_observation_to_llm_message(observation)
        [degraded] = resolve_artifact_images_for_llm([message], runtime.run.artifacts)
        assert not any(isinstance(block, ImageBlock) for block in degraded.tool_result.content), run_id
        assert any(
            isinstance(block, TextBlock) and f"[image unavailable: {ref.id}]" in block.text
            for block in degraded.tool_result.content
        ), run_id
