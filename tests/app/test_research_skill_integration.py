from __future__ import annotations

import copy
import json
import subprocess
import sys

import pytest

from austere.core.tools.contracts.invocation import ToolInvocation
from tests.helpers.research import SCRIPT
from tests.helpers.rollback import _started_runtime


@pytest.mark.asyncio
async def test_runtime_omits_graph_tools_preserves_legacy_state_and_reads_skill_uri(tmp_path):
    runtime = await _started_runtime(tmp_path)
    try:
        assert "research" not in runtime.run.state.data
        assert not any(t.name.startswith("research_graph_") for t in runtime.executor.provider.list())
        result = (
            await runtime.executor.execute(
                ToolInvocation(
                    tool_name="read_file",
                    arguments={"file_path": "austere://skills/research-graph/references/model.md"},
                    run_id=runtime.run.id,
                    node_id="tools",
                )
            )
        ).result
        assert result.status == "ok" and "Representation" in result.text
        legacy = {"schema_version": 99, "graphs": {"preserved": {"future": "raw payload"}}}
        runtime.run.state.data["research"] = copy.deepcopy(legacy)
        runtime.save_run()
        runtime.load_run(runtime.run.id)
        assert runtime.run.state.data["research"] == legacy
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_script_file_persists_independently_of_conversation_rollback(tmp_path):
    runtime = await _started_runtime(tmp_path)
    try:
        checkpoint = runtime.create_run_checkpoint(kind="turn_start")
        root = tmp_path / "workspace/.austere/research"
        process = subprocess.run(
            [sys.executable, "-I", str(SCRIPT), "--root", str(root), "graph", "create", "--input", "-"],
            input=json.dumps({"title": "test", "question": "why", "scope": "test", "depth": "standard"}),
            text=True,
            capture_output=True,
        )
        assert process.returncode == 0, process.stderr
        key = json.loads(process.stdout)["graph_id"]
        before = (root / (key + ".json")).read_bytes()
        assert runtime.rollback(checkpoint.checkpoint_id, restore_workspace=False).applied
        assert (root / (key + ".json")).read_bytes() == before
        assert "research" not in runtime.run.state.data
    finally:
        await runtime.close()
