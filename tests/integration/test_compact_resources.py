from __future__ import annotations

import json
import re

import pytest

from austere.core.agents import build_react_graph
from austere.core.context.builders.adaptive import AdaptiveHistoryBuilder
from austere.core.context.history_store import HistoryStore
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.llm.messages import LLMMessage, TextBlock, llm_message_text
from austere.core.orchestration.engine import GraphEngine
from austere.core.persistence.tool_outputs import ToolOutputStore
from austere.core.prompts.catalog import COMPACT_TASK_MESSAGE, SUMMARY_HEADER
from austere.core.resources import AustereResourceResolver
from austere.core.runtime.run import Run
from austere.core.tools.assembly.first_party import FirstPartyToolConfig, build_first_party_provider
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.executor import ToolExecutor


@pytest.mark.asyncio
async def test_compacted_resource_reference_remains_readable(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    history = HistoryStore()
    run = Run(id="compact-resources", history=history)
    store = ToolOutputStore(tmp_path / "runs")
    stored = store.write_text(
        run_id=run.id, invocation_id="log", text="setup complete\nverification pending\nnot relevant\n"
    )
    history.append_message(LLMMessage(role="user", content=[TextBlock("分析日志中的验证状态，不修改文件。")]))
    history.append_tool_observation(
        ToolObservation(
            tool_call_id="log",
            tool_name="read_file",
            arguments={"file_path": "log.txt"},
            result=ToolResult(status="ok", text=f"Full output: {stored.uri}"),
        )
    )
    summary = (
        "## 目标与边界\n分析日志，不修改文件。\n\n"
        "## 当前进展与依据\n已获得日志资源，验证状态尚未核实。\n\n"
        "## 待办与阻塞\n读取日志第 2 行并向用户汇报。\n\n"
        f"## 可回查材料\n- 验证日志：`{stored.uri}`，第 2 行。"
    )

    # Scripted output tests normalization, projection and real resource reads,
    # not whether a model follows the compaction prompt.
    class ResourceReadingLLM:
        def __init__(self):
            self.calls = 0

        async def generate_stream(self, messages, tools=None):
            self.calls += 1
            if self.calls == 1:
                assert llm_message_text(messages[-1]) == COMPACT_TASK_MESSAGE
                assert any(stored.uri in llm_message_text(message) for message in messages[:-1])
                yield StreamChunk(delta_type="text", text=f"<summary>\n{summary}\n</summary>")
            elif self.calls == 2:
                projected = next(
                    llm_message_text(message)
                    for message in messages
                    if llm_message_text(message).startswith(SUMMARY_HEADER)
                )
                assert projected == SUMMARY_HEADER + summary
                uri = re.search(r"austere://tool-output/[^`\s]+", projected).group()
                yield StreamChunk(
                    delta_type="tool_call",
                    tool_index=0,
                    tool_id="read-log",
                    tool_name="read_file",
                    tool_args=json.dumps({"file_path": uri, "offset": 2, "limit": 1}),
                )
            else:
                assert self.calls == 3
                assert any(
                    message.role == "tool" and "2\tverification pending" in llm_message_text(message)
                    for message in messages
                )
                yield StreamChunk(delta_type="text", text="验证尚未完成。")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    resolver = AustereResourceResolver.for_runtime(tool_output_store=store, current_run_id=lambda: run.id)
    provider = build_first_party_provider(
        FirstPartyToolConfig(tool_mode="host", workspace=[str(workspace)], resource_resolver=resolver)
    )
    executor = ToolExecutor(provider)
    llm = ResourceReadingLLM()
    builder = AdaptiveHistoryBuilder(token_budget=0, tools=executor.llm_tools())
    graph = build_react_graph(SingleModelRouter(llm), executor, llm_context=builder)
    run.state.data["force_compact"] = True

    await GraphEngine(max_auto_steps=10).run(graph, run)

    assert run.history.latest_summary().content == summary
    assert llm.calls == 3
    observation = next(
        observation
        for step in run.state.steps
        for observation in step.output.tool_observations
        if observation.tool_call_id == "read-log"
    )
    assert observation.arguments == {"file_path": stored.uri, "offset": 2, "limit": 1}
    assert observation.result.status == "ok"
    assert "2\tverification pending" in observation.result.text
    assert "setup complete" not in observation.result.text
    assert "not relevant" not in observation.result.text
