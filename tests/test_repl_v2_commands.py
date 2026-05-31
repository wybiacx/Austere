from __future__ import annotations

import time

import pytest

from austere.app.repl import _handle_command
from austere.app.runtime import AgentRuntimeV2
from austere.core.context.memory_store import MemoryStore
from austere.core.runtime.run import Run


def _runtime(tmp_path) -> AgentRuntimeV2:
    return AgentRuntimeV2(
        llm_config={"provider": "local", "model_name": "test", "api_key": "not-needed"},
        use_mcp=False,
        run_store_path=tmp_path / "runs",
    )


@pytest.mark.asyncio
async def test_resume_command_with_run_id_loads_saved_run(monkeypatch, tmp_path):
    monkeypatch.setattr("austere.app.repl.print_run_replay", lambda memory: None)
    saved_runtime = _runtime(tmp_path)
    saved_runtime.memory.append_message({"role": "user", "content": "saved"})
    snapshot = saved_runtime.save_run()

    runtime = _runtime(tmp_path)

    await _handle_command(f"/resume {snapshot.run_id}", runtime)

    assert runtime.run.id == snapshot.run_id
    assert list(runtime.memory.items())[0].content == {"role": "user", "content": "saved"}


@pytest.mark.asyncio
async def test_resume_command_latest_loads_latest_saved_run(monkeypatch, tmp_path):
    monkeypatch.setattr("austere.app.repl.print_run_replay", lambda memory: None)
    saved_runtime = _runtime(tmp_path)
    saved_runtime.memory.append_message({"role": "user", "content": "older"})
    saved_runtime.save_run()
    time.sleep(0.001)
    saved_runtime.run = Run(id="newer-run", memory=MemoryStore())
    saved_runtime.memory = saved_runtime.run.memory
    saved_runtime.memory.append_message({"role": "user", "content": "newer"})
    newer = saved_runtime.save_run()

    runtime = _runtime(tmp_path)

    await _handle_command("/resume latest", runtime)

    assert runtime.run.id == newer.run_id
    assert list(runtime.memory.items())[0].content == {"role": "user", "content": "newer"}
