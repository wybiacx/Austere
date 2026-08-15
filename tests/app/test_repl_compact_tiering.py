from __future__ import annotations

import pytest

from austere.app.attachments import (
    ingest_user_attachments,
)
from austere.core.context.history_store import HistoryItemKind
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult
from tests.helpers.llm_messages import llm_from_dict
from tests.helpers.repl_commands import (
    CompactOnlyLLM,
    RecordingReplUI,
    _install_compact_llm,
    _runtime,
    _session,
    run_manual_compact_v2,
)


@pytest.mark.asyncio
async def test_manual_compact_transcript_uses_attachment_summary_not_payload(tmp_path):
    runtime = _runtime(tmp_path)
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)
    image_path = tmp_path / "image.png"
    image_path.write_bytes(b"png bytes")
    runtime.history.append_message(ingest_user_attachments("describe", [image_path], runtime.run.artifacts))

    await run_manual_compact_v2(runtime, RecordingReplUI())

    assert "Attachments:" in llm.transcripts[0]
    assert "image.png" in llm.transcripts[0]
    assert "cG5nIGJ5dGVz" not in llm.transcripts[0]


def _stale_tool_observation(text: str) -> ToolObservation:
    return ToolObservation(
        tool_call_id="call-stale",
        tool_name="bash",
        arguments={"command": "cat big.log"},
        result=ToolResult(status="ok", text=text),
    )


@pytest.mark.asyncio
async def test_manual_compact_skips_llm_when_eviction_is_enough(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.token_budget = 20000
    runtime.compact_threshold = 0.5
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "task one"}))
    runtime.history.append_tool_observation(_stale_tool_observation("beta " * 15000))
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "task two"}))

    result = await _session(runtime).compact()

    assert result.status == "ok"
    assert "LLM compaction skipped" in result.message
    assert llm.modes == []  # 没有任何 LLM 调用
    markers = list(runtime.history.items(kind=HistoryItemKind.EVICTION))
    assert len(markers) == 1
    assert not list(runtime.history.items(kind=HistoryItemKind.SUMMARY))


@pytest.mark.asyncio
async def test_manual_compact_runs_llm_on_evicted_view_when_still_over_trigger(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.token_budget = 20000
    runtime.compact_threshold = 0.5
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "alpha " * 15000}))  # 不可淘汰
    runtime.history.append_tool_observation(_stale_tool_observation("beta " * 15000))
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "task two"}))

    result = await _session(runtime).compact()

    assert result.status == "ok"
    assert "then compacted" in result.message
    assert llm.modes == ["compact"]
    # flat transcript 用淘汰后视图
    assert "[tool result evicted from context]" in llm.transcripts[0]
    assert "beta beta" not in llm.transcripts[0]
    assert len(list(runtime.history.items(kind=HistoryItemKind.EVICTION))) == 1
    assert len(list(runtime.history.items(kind=HistoryItemKind.SUMMARY))) == 1


@pytest.mark.asyncio
async def test_manual_compact_reports_nothing_to_do_on_small_context(tmp_path):
    runtime = _runtime(tmp_path)
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "tiny conversation"}))

    result = await _session(runtime).compact()

    assert result.status == "ok"
    assert "nothing to compact" in result.message
    assert llm.modes == []
    assert not list(runtime.history.items(kind=HistoryItemKind.EVICTION))
    assert not list(runtime.history.items(kind=HistoryItemKind.SUMMARY))


@pytest.mark.asyncio
async def test_manual_compact_force_bypasses_tiering(tmp_path):
    """/compact force:跳过分级,预算内也直接全量 LLM 压缩(旧语义直通)。"""
    runtime = _runtime(tmp_path)  # 默认预算,小上下文本会走 skip 路径
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "tiny conversation"}))

    result = await _session(runtime).compact(force=True)

    assert result.status == "ok"
    assert result.message == "conversation compacted."
    assert llm.modes == ["compact"]
    assert not list(runtime.history.items(kind=HistoryItemKind.EVICTION))
    assert len(list(runtime.history.items(kind=HistoryItemKind.SUMMARY))) == 1


def test_manual_compact_input_boundary_reports_state_changes(tmp_path):
    """边界清理弹掉的持久化标志要能触发 skip 路径的 checkpoint。"""
    from austere.core.orchestration.nodes.context_gate_node import COMPACT_COMPLETED_KEY

    runtime = _runtime(tmp_path)
    assert runtime._manual_compact_input_boundary() is False
    runtime.run.state.data[COMPACT_COMPLETED_KEY] = True
    assert runtime._manual_compact_input_boundary() is True
    assert COMPACT_COMPLETED_KEY not in runtime.run.state.data


@pytest.mark.asyncio
async def test_manual_compact_zero_budget_keeps_legacy_full_compaction(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.token_budget = 0  # 计数关闭:分级不可用,保持旧行为
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "tiny conversation"}))
    runtime.history.append_tool_observation(_stale_tool_observation("beta " * 15000))

    result = await _session(runtime).compact()

    assert result.status == "ok"
    assert result.message == "conversation compacted."
    assert llm.modes == ["compact"]
    assert not list(runtime.history.items(kind=HistoryItemKind.EVICTION))
    assert len(list(runtime.history.items(kind=HistoryItemKind.SUMMARY))) == 1
