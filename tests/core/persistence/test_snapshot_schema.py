from __future__ import annotations

import pytest

from austere.core.persistence import (
    SnapshotVersionError,
    restore_run,
    snapshot_run,
    snapshot_to_dict,
)
from austere.core.persistence.snapshot import RunSnapshot
from tests.helpers.persistence_snapshot import _make_run


def test_m5_restore_rejects_unknown_schema_version():
    snapshot = RunSnapshot(schema_version=999, run_id="run_bad")

    with pytest.raises(SnapshotVersionError):
        restore_run(snapshot)


def test_m5_restore_rejects_v3_snapshots_after_graph_metadata_schema_bump():
    snapshot = snapshot_run(_make_run())
    legacy = snapshot_to_dict(snapshot)
    legacy["schema_version"] = 3
    legacy["graph"]["metadata"] = {"snapshot": True}

    with pytest.raises(SnapshotVersionError, match="unsupported snapshot schema version: 3"):
        restore_run(legacy)


def test_m5_restore_rejects_legacy_step_inputs_with_tools_but_no_llm_messages():
    snapshot = snapshot_to_dict(snapshot_run(_make_run()))
    inputs = snapshot["steps"][0]["inputs"]
    inputs.pop("llm_messages")
    inputs.pop("llm_tools")
    inputs["messages"] = []
    inputs["tools"] = [{"type": "function", "function": {"name": "make_artifact"}}]

    with pytest.raises(SnapshotVersionError, match="expected llm_messages/llm_tools"):
        restore_run(snapshot)
