from __future__ import annotations

import time

import pytest

from austere.app.runtime import AgentRuntimeV2
from austere.core.llm.attachment_resolution import resolve_artifact_images_for_llm
from austere.core.llm.messages import (
    ImageBlock,
)
from austere.core.persistence import (
    SQLiteRunStore,
)
from austere.core.resources import ResourceCapability, ResourceError
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.llm_messages import llm_from_dict, llm_text


def test_runtime_v2_saves_and_loads_run_snapshot(tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
    )
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "persist me"}))

    snapshot = runtime.save_run()

    restored = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
    )
    loaded = restored.load_run(snapshot.run_id)

    assert loaded.run_id == snapshot.run_id
    assert restored.run.id == runtime.run.id
    assert llm_text(list(restored.history.items())[0].content) == "persist me"
    assert [item.run_id for item in restored.list_saved_runs()] == [snapshot.run_id]


def test_runtime_resource_resolver_tracks_loaded_run(tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
    )
    assert runtime.tool_output_store is not None
    uri = "austere://tool-output/shared.txt"

    runtime.history.append_message(llm_from_dict({"role": "user", "content": "first"}))
    first = runtime.save_run()
    first_path = runtime.tool_output_store.output_dir(first.run_id) / "shared.txt"
    first_path.parent.mkdir(parents=True, exist_ok=True)
    first_path.write_text("first run\n", encoding="utf-8")

    runtime.clear_history()
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "second"}))
    second = runtime.save_run()
    second_path = runtime.tool_output_store.output_dir(second.run_id) / "shared.txt"
    second_path.parent.mkdir(parents=True, exist_ok=True)
    second_path.write_text("second run\n", encoding="utf-8")

    runtime.load_run(first.run_id)
    assert runtime.resource_resolver.resolve(uri, ResourceCapability.READ_TEXT).path == first_path

    runtime.load_run(second.run_id)
    assert runtime.resource_resolver.resolve(uri, ResourceCapability.READ_TEXT).path == second_path


def test_runtime_resource_resolver_reports_memory_only_tool_outputs_unavailable():
    from austere.core.persistence import InMemoryRunStore

    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store=InMemoryRunStore(),
    )

    assert runtime.tool_output_store is None
    with pytest.raises(ResourceError, match="durable tool output resources are not available"):
        runtime.resource_resolver.resolve("austere://tool-output/x.txt", ResourceCapability.READ_TEXT)


def test_runtime_save_run_preserves_user_attachment_content(tmp_path):
    image_path = tmp_path / "image.png"
    image_path.write_bytes(b"png bytes")
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
    )
    runtime.begin_turn("describe", attachments=[image_path])
    snapshot = runtime.save_run()
    image_path.unlink()

    restored = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
    )
    restored.load_run(snapshot.run_id)
    message = next(restored.history.items()).content
    resolved = resolve_artifact_images_for_llm([message], restored.run.artifacts)
    image_block = next(block for block in resolved[0].content if isinstance(block, ImageBlock))

    assert image_block.source == "base64"
    assert restored.run.artifacts.get(image_block.artifact_id).content == b"png bytes"


def test_runtime_save_run_creates_manual_save_checkpoint(tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store=SQLiteRunStore(tmp_path / "runs"),
    )
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "manual save"}))

    runtime.save_run()

    checkpoints = runtime.list_checkpoints()
    assert [checkpoint.kind for checkpoint in checkpoints] == ["manual_save"]
    assert checkpoints[0].summary == "manual save"


def test_runtime_incremental_checkpoint_summary_reads_llm_message(tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        autosave=True,
        run_store=SQLiteRunStore(tmp_path / "runs"),
    )
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "incremental summary"}))

    checkpoint = runtime.create_run_checkpoint(kind="turn_start")

    assert checkpoint is not None
    assert checkpoint.summary == "incremental summary"


def test_runtime_v2_save_run_records_workspace_metadata(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instruction_cwd=workspace,
    )

    snapshot = runtime.save_run()

    assert snapshot.graph.metadata.cwd == str(workspace.resolve())
    assert snapshot.graph.metadata.workspaces == (str(workspace.resolve()),)
    assert snapshot.graph.metadata.tool_mode == "host"


def test_runtime_v2_loads_latest_run_snapshot(tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
    )
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "older"}))
    older = runtime.save_run()

    runtime.clear_history()
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "newer"}))
    newer = runtime.save_run()

    restored = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
    )
    loaded = restored.load_latest_run()

    assert loaded.run_id == newer.run_id
    assert loaded.run_id != older.run_id
    assert llm_text(list(restored.history.items())[0].content) == "newer"


def test_runtime_v2_loads_latest_matching_current_workspace_before_global_latest(tmp_path):
    first_workspace = tmp_path / "first"
    second_workspace = tmp_path / "second"
    first_workspace.mkdir()
    second_workspace.mkdir()
    first = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instruction_cwd=first_workspace,
    )
    first.history.append_message(llm_from_dict({"role": "user", "content": "first"}))
    first_saved = first.save_run()
    time.sleep(0.001)

    second = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instruction_cwd=second_workspace,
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
        run_store_path=tmp_path / "runs",
        instruction_cwd=first_workspace,
    )
    loaded = restored.load_latest_run()

    assert loaded.run_id == first_saved.run_id
    assert restored.latest_run_used_workspace_fallback is False
    assert llm_text(list(restored.history.items())[0].content) == "first"


def test_runtime_v2_loads_latest_matching_non_primary_workspace_before_global_latest(tmp_path):
    primary_workspace = tmp_path / "primary"
    shared_workspace = tmp_path / "shared"
    other_workspace = tmp_path / "other"
    primary_workspace.mkdir()
    shared_workspace.mkdir()
    other_workspace.mkdir()
    matching = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instruction_cwd=primary_workspace,
        mcp_workspace=[str(primary_workspace), str(shared_workspace)],
    )
    matching.history.append_message(llm_from_dict({"role": "user", "content": "shared"}))
    matching_saved = matching.save_run()
    time.sleep(0.001)

    global_latest = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instruction_cwd=other_workspace,
    )
    global_latest.history.append_message(llm_from_dict({"role": "user", "content": "other"}))
    global_latest.save_run()

    restored = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instruction_cwd=shared_workspace,
    )
    loaded = restored.load_latest_run()

    assert loaded.run_id == matching_saved.run_id
    assert restored.latest_run_used_workspace_fallback is False
    assert llm_text(list(restored.history.items())[0].content) == "shared"


def test_runtime_v2_load_latest_falls_back_to_global_latest_when_workspace_has_no_match(tmp_path):
    saved_workspace = tmp_path / "saved"
    other_workspace = tmp_path / "other"
    saved_workspace.mkdir()
    other_workspace.mkdir()
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instruction_cwd=saved_workspace,
    )
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "global"}))
    saved = runtime.save_run()

    restored = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instruction_cwd=other_workspace,
    )
    loaded = restored.load_latest_run()

    assert loaded.run_id == saved.run_id
    assert restored.latest_run_used_workspace_fallback is True
