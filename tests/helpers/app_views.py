from __future__ import annotations

from pathlib import Path

from austere.app.runtime import AgentRuntimeV2
from austere.core.instructions import InstructionBundle
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers import RiskLevel
from austere.core.tools.providers.local import LocalToolProvider


def _runtime(tmp_path: Path) -> AgentRuntimeV2:
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instructions=InstructionBundle(),
    )
    provider = LocalToolProvider()
    provider.register(
        "bash",
        "Run a command.",
        {"type": "object", "properties": {"command": {"type": "string"}}},
        lambda command: command,
        risk=RiskLevel.RUNS_CODE,
    )
    runtime.tooling.executor = ToolExecutor(provider)
    return runtime
