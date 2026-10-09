"""Shared rollback fixtures: a started runtime and an encoded user message."""

from __future__ import annotations

import uuid

from austere.app.runtime import AgentRuntimeV2
from austere.core.llm.messages import LLMMessage, TextBlock
from austere.core.persistence import (
    SQLiteRunStore,
)
from austere.core.persistence.rollback_operation import RollbackOperation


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


def _prepare_pending_rollback(runtime: AgentRuntimeV2) -> RollbackOperation:
    """Persist an interrupted conversation rollback for frontend recovery tests."""
    runtime.autosave = True
    runtime.history.append_message(LLMMessage(role="user", content=[TextBlock("before")]))
    marker = runtime.create_run_checkpoint(kind="turn_start")
    assert marker is not None
    checkpoint = runtime.run_store.load_run_checkpoint(runtime.run.id, marker.checkpoint_id)
    runtime.history.append_message(LLMMessage(role="user", content=[TextBlock("after")]))
    runtime.run.state.done = True
    runtime.save_run()
    operation = RollbackOperation(
        operation_id=uuid.uuid4().hex,
        checkpoint=checkpoint,
        original=runtime.snapshot(),
        restore_workspace=False,
        revision=runtime.run_store.rollback_revision(runtime.run.id),
    )
    return runtime.run_store.prepare_rollback(operation)
