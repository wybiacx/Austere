from __future__ import annotations

from austere.app.runtime import AgentRuntimeV2
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.context.history_store import HistoryStore
from austere.core.context.runtime_reminders import (
    RuntimeReminder,
    runtime_reminder_message,
)
from austere.core.instructions import InstructionBundle
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider


def _reminder_metadata() -> HistoryMetadata:
    return HistoryMetadata(runtime_reminder=True)


def _append_reminder(store: HistoryStore, content: str) -> None:
    store.append_message(
        runtime_reminder_message([RuntimeReminder(name="a", content=content)]),
        metadata=_reminder_metadata(),
    )


def _runtime(tmp_path) -> AgentRuntimeV2:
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
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())
    return runtime
