from __future__ import annotations

import pytest

from austere.app.runtime import AgentRuntimeV2
from austere.app.session import AgentSession
from austere.core.context import TiktokenCounter
from austere.core.context.builders.adaptive import COMPACT_TASK_MESSAGE
from austere.core.context.history_store import HistoryItemKind
from austere.core.instructions import InstructionBundle
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.llm.capabilities import ModelCapabilities
from austere.core.llm.errors import LLMProviderStreamError
from austere.core.llm.messages import llm_message_text
from austere.core.persistence import restore_run
from austere.core.runtime.human import is_waiting_for_human
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider


class CapacityLLM:
    capabilities = ModelCapabilities(context_window=200_000)

    def __init__(self, *, fail_compact=False, window=200_000):
        self.capabilities = ModelCapabilities(context_window=window)
        self.fail_compact = fail_compact
        self.requested_tools = False
        self.requests = []
        self.counter = TiktokenCounter()

    async def generate_stream(self, messages, tools=None):
        compact = bool(messages and llm_message_text(messages[-1]) == COMPACT_TASK_MESSAGE)
        tokens = self.counter.count(messages, tools, include_image_payload=False)
        output = 512  # Simulate the provider's own output allowance.
        self.requests.append((compact, tokens, output))
        if tokens + output > self.capabilities.context_window:
            raise LLMProviderStreamError("input exceeds context window", error_type="context_length_exceeded")
        if compact:
            if self.fail_compact:
                raise RuntimeError("simulated outage")
            yield StreamChunk(delta_type="text", text="<summary>Read the results; continue the task.</summary>")
        elif not self.requested_tools:
            self.requested_tools = True
            for index in range(2):
                yield StreamChunk(
                    delta_type="tool_call",
                    tool_index=index,
                    tool_id=f"call-{index}",
                    tool_name="read_data",
                    tool_args="{}",
                )
        else:
            yield StreamChunk(delta_type="text", text="done")
        yield StreamChunk(
            delta_type="done", usage={"prompt_tokens": tokens, "completion_tokens": 20, "total_tokens": tokens + 20}
        )


def _runtime(tmp_path, model):
    runtime = AgentRuntimeV2(
        llm_config={"provider": "chat_completions", "model_name": "test", "api_key": "not-needed"},
        run_store_path=tmp_path / "runs",
        instruction_cwd=tmp_path,
        mcp_workspace=[str(tmp_path)],
        instructions=InstructionBundle(),
        memory_enabled=False,
        skills_enabled=False,
        token_budget=200_000,
        compact_threshold=0.9,
        max_auto_steps=12,
        autosave=True,
    )
    provider = LocalToolProvider()
    provider.register("read_data", "Return sample data", {"type": "object", "properties": {}}, lambda: "beta " * 80_000)
    runtime.tooling.executor = ToolExecutor(provider)
    runtime.models.router = SingleModelRouter(model)
    return runtime


@pytest.mark.asyncio
async def test_capacity_follows_acquired_compact_model_not_main_model(tmp_path):
    main = CapacityLLM()
    compact = CapacityLLM(window=4096)

    class SplitRouter:
        async def acquire(self, node_id, purpose):
            return compact if purpose == "compact" else main

    runtime = _runtime(tmp_path, main)
    runtime.models.router = SplitRouter()
    try:
        with pytest.raises(LLMProviderStreamError):
            await AgentSession(runtime).submit_message("alpha " * 12000)
        assert runtime.run.state.current_node == "compact"
        assert not list(runtime.history.items(kind=HistoryItemKind.SUMMARY))
        assert len(compact.requests) == 1
        assert compact.requests[0][1] > 4096
        assert len(main.requests) == 1
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["automatic", "manual", "reload_resume"])
async def test_threshold_compaction_can_be_summarized_and_resumed(tmp_path, entry):
    model = CapacityLLM(fail_compact=entry != "automatic")
    runtime = _runtime(tmp_path, model)
    session = AgentSession(runtime)
    try:
        if entry == "automatic":
            result = await session.submit_message("alpha " * 12000)
        else:
            with pytest.raises(RuntimeError, match="simulated outage"):
                await session.submit_message("alpha " * 12000)
            assert not list(runtime.history.items(kind=HistoryItemKind.SUMMARY))
            assert runtime.run.state.current_node == "compact"
            model.fail_compact = False
            model.requests.clear()
            if entry == "manual":
                runtime.models.token_budget = 0
                result = await session.compact()
            else:
                run_id = runtime.run.id
                await runtime.close()
                runtime = _runtime(tmp_path, model)
                runtime.load_run(run_id)
                session = AgentSession(runtime)
                result = await session.resume_current()
        assert result.status == "ok"
        assert is_waiting_for_human(runtime.run.state)
        assert len(list(runtime.history.items(kind=HistoryItemKind.SUMMARY))) == 1
        assert sum(compact for compact, _, _ in model.requests) == 1
        assert all(tokens + output <= 200_000 for _, tokens, output in model.requests)
        assert all(output > 0 for compact, _, output in model.requests if compact)
        results = list(runtime.history.items(kind=HistoryItemKind.TOOL_RESULT))
        assert len(results) == 2
        assert all(item.content.result.text == "beta " * 80_000 for item in results)
        restored = restore_run(runtime.run_store.load(runtime.run.id))
        assert is_waiting_for_human(restored.state)
        assert len(list(restored.history.items(kind=HistoryItemKind.SUMMARY))) == 1
    finally:
        await runtime.close()
