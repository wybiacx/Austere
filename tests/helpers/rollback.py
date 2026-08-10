"""Shared rollback fixtures: a started runtime and an encoded user message."""

from __future__ import annotations

from austere.app.runtime import AgentRuntimeV2
from austere.core.persistence import (
    SQLiteRunStore,
)


def _encoded_user_message(text: str) -> dict:
    return {
        "role": "user",
        "content": [{"type": "text", "text": text}],
        "reasoning": None,
        "tool_calls": [],
        "tool_result": None,
        "metadata": {},
    }


async def _started_runtime(tmp_path) -> AgentRuntimeV2:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1:11434/v1",
        },
        instruction_cwd=workspace,
        mcp_workspace=[str(workspace)],
        autosave=True,
        run_store=SQLiteRunStore(tmp_path / "runs"),
    )
    await runtime.start(lambda _invocation: True)
    return runtime
