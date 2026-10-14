from __future__ import annotations

import sqlite3

from austere.app.runtime import AgentRuntimeV2
from austere.core.context.window import ContextWindow, TruncationReport
from austere.core.llm.messages import LLMToolSchema
from austere.core.persistence import (
    SQLiteRunStore,
    restore_run,
)
from austere.core.runtime.step import Step, StepOutput, Usage
from tests.helpers.llm_messages import llm_from_dict, llm_text


def test_agent_runtime_v2_checkpoint_uses_incremental_sqlite_store(tmp_path):
    class CheckpointOnlySQLiteRunStore(SQLiteRunStore):
        def save(self, snapshot):
            raise AssertionError("full snapshot save should not be used for checkpoints")

    store = CheckpointOnlySQLiteRunStore(tmp_path / "runs")
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        autosave=True,
        run_store=store,
    )
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "checkpoint only"}))

    def fail_snapshot(**_kwargs):
        raise AssertionError("full runtime snapshot should not be used for SQLite autosave checkpoints")

    runtime.persistence.snapshot = fail_snapshot
    runtime.checkpoint_run()
    loaded = restore_run(store.load(runtime.run.id))

    assert llm_text(list(loaded.history.items())[0].content) == "checkpoint only"
    assert runtime.list_checkpoints() == []


def test_sqlite_autosave_skips_node_boundary_and_lightweights_step_inputs(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs")
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        autosave=True,
        run_store=store,
    )
    long_text = "long-context-" + ("x" * 10_000)
    for index in range(3):
        runtime.history.append_message(llm_from_dict({"role": "user", "content": f"{long_text}-{index}"}))
        runtime.run.state.steps.append(
            Step(
                id=f"step_{index}",
                node_id="llm",
                inputs=ContextWindow(
                    llm_messages=[
                        llm_from_dict(message) for message in [{"role": "user", "content": f"{long_text}-{index}"}]
                    ],
                    llm_tools=[
                        LLMToolSchema(name="large_tool", description=long_text, input_schema={"type": "object"})
                    ],
                    estimated_tokens=100 + index,
                    estimator_version=1,
                    model_source="provider:model",
                    calibrated_tokens=150 + index,
                    truncation_report=TruncationReport(
                        original_tokens=200 + index,
                        final_tokens=100 + index,
                        overflow_tokens=index,
                        strategy="adaptive",
                        calibration_ratio=1.5,
                    ),
                ),
                output=StepOutput(text=f"ok {index}"),
                usage=Usage(total_tokens=1),
            )
        )
        runtime.checkpoint_run()

    loaded = restore_run(store.load(runtime.run.id))

    assert runtime.list_checkpoints() == []
    assert loaded.state.steps[-1].inputs.llm_messages == []
    assert loaded.state.steps[-1].inputs.llm_tools is None
    assert loaded.state.steps[-1].inputs.estimated_tokens == 102
    assert loaded.state.steps[-1].inputs.calibrated_tokens == 152
    assert loaded.state.steps[-1].inputs.estimator_version == 1
    assert loaded.state.steps[-1].inputs.model_source == "provider:model"
    assert loaded.state.steps[-1].inputs.truncation_report is not None
    assert loaded.state.steps[-1].inputs.truncation_report.original_tokens == 202
    assert loaded.state.steps[-1].inputs.truncation_report.calibration_ratio == 1.5
    with sqlite3.connect(store.run_db_path(runtime.run.id)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM run_checkpoints").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM checkpoint_step_refs").fetchone()[0] == 0
        inputs_json = conn.execute(
            """
            SELECT inputs_json
            FROM step_entities AS s
            JOIN current_step_refs AS r ON r.entity_hash = s.entity_hash
            ORDER BY r.position DESC
            LIMIT 1
            """
        ).fetchone()[0]
    assert long_text not in inputs_json


def test_agent_runtime_v2_uses_injected_sqlite_store_and_latest_workspace_match(tmp_path):
    first_workspace = tmp_path / "first"
    second_workspace = tmp_path / "second"
    first_workspace.mkdir()
    second_workspace.mkdir()
    store = SQLiteRunStore(tmp_path / "runs")
    first = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=first_workspace,
        run_store=store,
    )
    first.history.append_message(llm_from_dict({"role": "user", "content": "first"}))
    first_saved = first.save_run()
    second = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=second_workspace,
        run_store=store,
    )
    second.history.append_message(llm_from_dict({"role": "user", "content": "second"}))
    second.save_run()

    restored = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=first_workspace,
        run_store=SQLiteRunStore(tmp_path / "runs"),
    )
    loaded = restored.load_latest_run()

    assert loaded.run_id == first_saved.run_id
    assert restored.latest_run_used_workspace_fallback is False
    assert llm_text(list(restored.history.items())[0].content) == "first"


def test_agent_runtime_v2_latest_skips_unsupported_sqlite_schema_version(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    store = SQLiteRunStore(tmp_path / "runs")
    bad = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=workspace,
        run_store=store,
    )
    bad.history.append_message(llm_from_dict({"role": "user", "content": "bad"}))
    bad_saved = bad.save_run()
    good = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=workspace,
        run_store=store,
    )
    good.history.append_message(llm_from_dict({"role": "user", "content": "good"}))
    good_saved = good.save_run()
    with sqlite3.connect(store.db_path) as conn:
        conn.execute(
            "UPDATE runs SET schema_version = 999, updated_at = updated_at + 100 WHERE run_id = ?",
            (bad_saved.run_id,),
        )

    restored = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instruction_cwd=workspace,
        run_store=SQLiteRunStore(tmp_path / "runs"),
    )
    loaded = restored.load_latest_run()

    assert loaded.run_id == good_saved.run_id
    assert llm_text(list(restored.history.items())[0].content) == "good"
