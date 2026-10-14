from __future__ import annotations

import logging

import pytest

from austere.app.runtime import AgentRuntimeV2
from austere.core.tools.assembly.first_party import FirstPartyToolConfig, build_first_party_provider
from austere.core.tools.contracts.provider import RiskLevel
from austere.core.tools.contracts.result import PersistedToolOutput, ToolResult, ToolResultOutput
from austere.core.tools.flow.journal import ToolInvocationRecord
from tests.helpers.llm_messages import llm_from_dict


def _record_finished_tool_output(runtime: AgentRuntimeV2, invocation_id: str, stored, *, created_at: float) -> None:
    _record_finished_tool_output_path(
        runtime,
        invocation_id,
        str(stored.path),
        created_at=created_at,
        full_output_uri=stored.uri,
    )


def _record_finished_tool_output_path(
    runtime: AgentRuntimeV2,
    invocation_id: str,
    full_output_path: str,
    *,
    created_at: float,
    full_output_uri: str = "austere://tool-output/output.txt",
) -> None:
    runtime.tool_journal.record_planned(
        ToolInvocationRecord(
            invocation_id=invocation_id,
            run_id=runtime.run.id,
            step_id="step_1",
            node_id="tools",
            tool_call_id=invocation_id,
            batch_index=0,
            tool_name="bash",
            arguments={"command": "long output"},
            risk=RiskLevel.RUNS_CODE,
            provider="first_party",
            created_at=created_at,
            updated_at=created_at,
        )
    )
    runtime.tool_journal.record_finished(
        invocation_id,
        ToolResult(
            status="ok",
            text="truncated",
            output=ToolResultOutput(
                persisted=PersistedToolOutput(
                    path=full_output_path,
                    uri=full_output_uri,
                    chars=0,
                    sha256="",
                )
            ),
        ),
        continue_batch=True,
        continue_graph=True,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("restore_workspace", [False, True])
async def test_runtime_rollback_prunes_tool_outputs_after_checkpoint(tmp_path, restore_workspace):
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
        autosave=True,
        mcp_workspace=[str(workspace)],
    )
    assert runtime.tool_output_store is not None
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "baseline"}))
    runtime.save_run()
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None

    kept = runtime.tool_output_store.write_text(
        run_id=runtime.run.id,
        invocation_id="before_checkpoint",
        text="kept output\n",
    )
    stale = runtime.tool_output_store.write_text(
        run_id=runtime.run.id,
        invocation_id="after_checkpoint",
        text="stale output\n",
    )
    missing = runtime.tool_output_store.write_text(
        run_id=runtime.run.id,
        invocation_id="missing_after_checkpoint",
        text="already gone\n",
    )
    missing.path.unlink()

    _record_finished_tool_output(runtime, "before_checkpoint", kept, created_at=checkpoint.created_at - 1)
    _record_finished_tool_output(runtime, "after_checkpoint", stale, created_at=checkpoint.created_at + 1)
    _record_finished_tool_output(runtime, "missing_after_checkpoint", missing, created_at=checkpoint.created_at + 2)
    _record_finished_tool_output_path(
        runtime,
        "invalid_after_checkpoint",
        str(tmp_path / "outside.txt"),
        created_at=checkpoint.created_at + 3,
    )

    result = runtime.rollback(checkpoint.checkpoint_id, restore_workspace=restore_workspace)

    assert result.applied is True
    assert kept.path.exists()
    assert not stale.path.exists()
    assert runtime.tool_journal.get("after_checkpoint") is None

    provider = build_first_party_provider(
        FirstPartyToolConfig(
            tool_mode="host",
            workspace=[str(workspace)],
            readonly_roots_provider=runtime.workspace.readonly_roots,
            resource_resolver=runtime.resource_resolver,
        )
    )
    list_result = await provider.invoke("list_directory", {"path": "austere://tool-output/"})
    kept_read = await provider.invoke("read_file", {"file_path": kept.uri})
    stale_read = await provider.invoke("read_file", {"file_path": stale.uri})

    assert kept.path.name in list_result.text
    assert stale.path.name not in list_result.text
    assert "kept output" in kept_read.text
    assert "file not found" in stale_read.text


def test_rollback_prunes_ui_diff_without_touching_other_files(tmp_path):
    from dataclasses import asdict
    from types import SimpleNamespace

    from austere.app.runtime.rollback import RollbackService
    from austere.core.persistence.tool_outputs import ToolOutputStore

    store = ToolOutputStore(tmp_path / "runs")
    saved = store.write_text(run_id="run-1", invocation_id="diff", text="complete diff")
    outside = tmp_path / "outside.txt"
    outside.write_text("keep")
    records = [
        SimpleNamespace(
            created_at=created,
            result=ToolResult(status="ok", display_metadata={"diff_output": {"persisted": ref}}),
        )
        for created, ref in ((2, asdict(saved)), (3, {"path": str(outside)}))
    ]
    records[0].result.display_metadata["diff_output"]["persisted"]["path"] = str(saved.path)
    resources = SimpleNamespace(
        tool_output_store=store, tool_journal=SimpleNamespace(records_for_run=lambda _: records)
    )
    rollbacks = RollbackService(slot=None, resources=resources, workspace=None, persistence=None, recovery=None)
    rollbacks.prune_tool_outputs_after("run-1", created_after=1)
    assert not saved.path.exists()
    assert outside.read_text() == "keep"


@pytest.mark.asyncio
async def test_rollback_keeps_subagent_answers_out_of_tool_output_prune(tmp_path, caplog):
    # 同步 explore 落盘的 journal 形状:persisted.path 是真实答案路径、URI
    # 指向 subagent 命名空间。prune 按 URI 命名空间显式跳过——答案文件
    # 刻意保留(与后台路径的 rollback 结算一致),也不产生
    # delete_output_path 的路径归属 ValueError 噪声 warning。
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        autosave=True,
        mcp_workspace=[str(tmp_path)],
    )
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "baseline"}))
    runtime.save_run()
    checkpoint = runtime.create_run_checkpoint(kind="turn_start")
    assert checkpoint is not None

    answer_path = runtime.subagent_output_store.write_text(runtime.run.id, "aaaabbbbcccc", "sync answer\n")
    _record_finished_tool_output_path(
        runtime,
        "sync_explore_after_checkpoint",
        str(answer_path),
        created_at=checkpoint.created_at + 1,
        full_output_uri="austere://subagent/aaaabbbbcccc.md",
    )

    with caplog.at_level(logging.WARNING):
        result = runtime.rollback(checkpoint.checkpoint_id)

    assert result.applied is True
    assert answer_path.exists()
    assert "Failed to prune tool output" not in caplog.text
