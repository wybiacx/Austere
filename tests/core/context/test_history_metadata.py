from __future__ import annotations

import pytest

from austere.core.artifacts import ArtifactRef
from austere.core.context.history_metadata import (
    HistoryMetadata,
    PlanHandoffStatus,
    node_metadata,
    plan_handoff_metadata,
    plan_internal_metadata,
)
from austere.core.context.history_store import HistoryItem, HistoryItemKind, HistoryStore
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult
from tests.helpers.llm_messages import llm_from_dict


def test_history_metadata_round_trips_explicit_fields():
    raw = {
        "run_id": "run_1",
        "node_id": "plan_review",
        "step_id": "step_1",
        "plan_internal": True,
        "react_context": True,
        "tool_call_id": "call_1",
        "tool_name": "read_file",
        "arguments": {"path": "README.md"},
        "invocation_id": "inv_1",
        "recovered_from_journal": True,
        "recovery_invocation_id": "inv_recovered",
        "plan": True,
        "plan_handoff": True,
        "plan_handoff_status": "approved",
        "plan_id": "plan_1",
        "plan_version": 2,
        "plan_approved": True,
        "approved_plan": "Plan\n1. Build",
        "interrupted": True,
        "partial": True,
        "reason": "frontend stop signal",
        "canceled_by": "user",
        "source": "provider_stream",
        "artifact_id": "artifact_1",
        "name": "report.txt",
        "kind": "file",
    }

    metadata = HistoryMetadata.from_dict({**raw, "ignored": "field"})

    assert metadata.plan_handoff_status == PlanHandoffStatus.APPROVED
    assert metadata.to_dict() == raw


class _StringSubclass(str):
    pass


@pytest.mark.parametrize("value", ["approved", _StringSubclass("approved"), PlanHandoffStatus.APPROVED, None, 123])
def test_history_metadata_normalizes_string_subclasses(value):
    metadata = HistoryMetadata.from_dict({"run_id": value, "plan_handoff_status": value})

    assert type(metadata.run_id) is str
    assert metadata.run_id == ("" if value is None else str(value))
    assert metadata.plan_handoff_status == (PlanHandoffStatus.APPROVED if value == "approved" else None)
    assert HistoryMetadata.from_dict(metadata.to_dict()) == metadata


def test_history_metadata_defaults_and_sparse_to_dict():
    metadata = HistoryMetadata.from_dict({})

    assert metadata == HistoryMetadata()
    assert metadata.to_dict() == {}


def test_history_metadata_ignores_unknown_plan_handoff_status():
    metadata = HistoryMetadata.from_dict({"plan_handoff_status": "paused"})

    assert metadata.plan_handoff_status is None
    assert metadata.to_dict() == {}


def test_history_metadata_tolerates_bad_field_types_at_decode_boundary():
    metadata = HistoryMetadata.from_dict(
        {
            "run_id": 123,
            "plan_internal": "true",
            "arguments": "not-a-dict",
            "plan_version": "bad",
        }
    )

    assert metadata.run_id == "123"
    assert metadata.plan_internal is False
    assert metadata.arguments is None
    assert metadata.plan_version is None


def test_history_metadata_merge_applies_only_non_default_overlay_fields():
    base = node_metadata("run_1", "llm", "step_1")
    overlay = HistoryMetadata(interrupted=True, reason="stop")

    assert base.merge(overlay) == HistoryMetadata(
        run_id="run_1",
        node_id="llm",
        step_id="step_1",
        interrupted=True,
        reason="stop",
    )


def test_history_metadata_merge_allows_explicit_non_default_override():
    base = node_metadata("run_1", "llm", "step_1")
    overlay = HistoryMetadata(node_id="plan_review")

    assert base.merge(overlay).node_id == "plan_review"


def test_history_metadata_helpers_return_typed_metadata():
    assert node_metadata("run_1", "llm", "step_1") == HistoryMetadata(
        run_id="run_1",
        node_id="llm",
        step_id="step_1",
    )
    assert plan_internal_metadata("run_1", "plan_tools") == HistoryMetadata(
        run_id="run_1",
        node_id="plan_tools",
        plan_internal=True,
    )
    assert plan_handoff_metadata(
        status=PlanHandoffStatus.APPROVED,
        plan_id="plan_1",
        plan_version=3,
        approved=True,
        approved_plan="Plan",
    ) == HistoryMetadata(
        react_context=True,
        plan_handoff=True,
        plan_handoff_status=PlanHandoffStatus.APPROVED,
        plan_id="plan_1",
        plan_version=3,
        plan_approved=True,
        approved_plan="Plan",
    )


def test_history_item_stores_history_metadata_natively():
    metadata = HistoryMetadata(run_id="run_1", node_id="llm")
    item = HistoryItem(id="item_1", kind=HistoryItemKind.MESSAGE, content=None, metadata=metadata)

    assert item.metadata is metadata


def test_history_item_rejects_dict_metadata():
    with pytest.raises(TypeError, match="HistoryItem.metadata expects HistoryMetadata"):
        HistoryItem(
            id="item_1",
            kind=HistoryItemKind.MESSAGE,
            content=None,
            metadata={"node_id": "llm"},  # type: ignore[arg-type]
        )


def test_history_store_append_rejects_item_with_mutated_dict_metadata():
    store = HistoryStore()
    item = HistoryItem(id="item_1", kind=HistoryItemKind.MESSAGE, content=None)
    item.metadata = {"node_id": "llm"}  # type: ignore[assignment]

    with pytest.raises(TypeError, match="HistoryStore.append\\(\\) expects HistoryItem.metadata"):
        store.append(item)


def test_history_store_append_message_rejects_dict_metadata():
    store = HistoryStore()

    with pytest.raises(TypeError, match="append_message\\(\\) expects HistoryMetadata"):
        store.append_message(
            llm_from_dict({"role": "user", "content": "hello"}),
            metadata={"node_id": "llm"},  # type: ignore[arg-type]
        )


def test_history_store_append_summary_rejects_dict_metadata():
    store = HistoryStore()

    with pytest.raises(TypeError, match="append_summary\\(\\) expects HistoryMetadata"):
        store.append_summary("summary", metadata={"node_id": "summarize"})  # type: ignore[arg-type]


def test_history_store_append_tool_observation_rejects_dict_metadata():
    store = HistoryStore()
    observation = ToolObservation(
        tool_call_id="call_1",
        tool_name="read_file",
        arguments={},
        result=ToolResult(status="ok", text="done"),
    )

    with pytest.raises(TypeError, match="append_tool_observation\\(\\) expects HistoryMetadata"):
        store.append_tool_observation(observation, metadata={"step_id": "step_1"})  # type: ignore[arg-type]


def test_history_store_append_artifact_ref_rejects_dict_metadata():
    store = HistoryStore()
    artifact = ArtifactRef(id="artifact_1", name="report.txt")

    with pytest.raises(TypeError, match="append_artifact_ref\\(\\) expects HistoryMetadata"):
        store.append_artifact_ref(artifact, metadata={"artifact_id": "artifact_1"})  # type: ignore[arg-type]
