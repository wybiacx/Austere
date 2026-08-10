from __future__ import annotations

import pytest

from austere.core.context.history_store import HistoryStore
from austere.core.runtime.run import Run
from tests.helpers.llm_messages import llm_from_dict
from tests.helpers.repl_commands import (
    RecordingReplUI,
    _handle_command,
    _runtime,
)


@pytest.mark.asyncio
async def test_delete_run_command_deletes_specific_saved_run(tmp_path):
    saved_runtime = _runtime(tmp_path)
    saved_runtime.history.append_message(llm_from_dict({"role": "user", "content": "delete me"}))
    snapshot = saved_runtime.save_run()
    frontend = RecordingReplUI()

    await _handle_command(f"/delete-run {snapshot.run_id}", saved_runtime, frontend)

    with pytest.raises(FileNotFoundError):
        saved_runtime.load_run(snapshot.run_id)
    assert f"deleted run: {snapshot.run_id}" in frontend.info_messages


@pytest.mark.asyncio
async def test_delete_run_command_rejects_latest_alias(tmp_path):
    runtime = _runtime(tmp_path)
    frontend = RecordingReplUI()

    await _handle_command("/delete-run latest", runtime, frontend)

    assert "usage: /delete-run <run_id>" in frontend.info_messages


@pytest.mark.asyncio
async def test_prune_runs_done_deletes_only_completed_runs(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.run.state.done = True
    done = runtime.save_run()
    runtime.run = Run(id="waiting-run", history=HistoryStore())
    runtime.history = runtime.run.history
    runtime.run.state.current_node = "human"
    waiting = runtime.save_run()
    frontend = RecordingReplUI()

    await _handle_command("/prune-runs --done", runtime, frontend)

    assert [record.run_id for record in runtime.list_saved_run_records()] == [waiting.run_id]
    assert "deleted 1 completed run(s)." in frontend.info_messages
    with pytest.raises(FileNotFoundError):
        runtime.load_run(done.run_id)
