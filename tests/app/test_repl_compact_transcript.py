from __future__ import annotations

import pytest

from austere.app.attachments import ingest_user_attachments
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


@pytest.mark.asyncio
@pytest.mark.parametrize("budget", [0, 1000, 200000])
@pytest.mark.parametrize("text", ["small result", "beta " * 8000], ids=["small", "large"])
async def test_manual_compact_always_summarizes_full_tool_results(tmp_path, budget, text):
    runtime = _runtime(tmp_path)
    runtime.models.token_budget = budget
    llm = CompactOnlyLLM()
    _install_compact_llm(runtime, llm)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "task one"}))
    observation = ToolObservation(
        tool_call_id="call-1", tool_name="read_file", arguments={}, result=ToolResult(status="ok", text=text)
    )
    runtime.history.append_tool_observation(observation)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "task two"}))

    result = await _session(runtime).compact()

    assert result.status == "ok"
    assert result.message == "conversation compacted."
    assert llm.modes == ["compact"]
    assert text in llm.transcripts[0]
    assert len(list(runtime.history.items(kind=HistoryItemKind.SUMMARY))) == 1
    assert next(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT)).content == observation


def test_manual_compact_input_boundary_clears_stale_flags(tmp_path):
    from austere.core.runtime.compaction_state import COMPACT_COMPLETED_KEY
    from austere.core.runtime.plan import mark_plan_entry_used, plan_entry_used

    runtime = _runtime(tmp_path)
    runtime.run.state.data[COMPACT_COMPLETED_KEY] = True
    mark_plan_entry_used(runtime.run.state)

    runtime.turns.manual_compact_input_boundary()
    runtime.turns.manual_compact_input_boundary()

    assert COMPACT_COMPLETED_KEY not in runtime.run.state.data
    assert not plan_entry_used(runtime.run.state)
