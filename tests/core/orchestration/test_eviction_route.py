from __future__ import annotations

import pytest

from austere.core.agents import build_react_graph
from austere.core.context.builders.adaptive import COMPACT_TASK_MESSAGE, AdaptiveHistoryBuilder
from austere.core.context.eviction import (
    EvictionRecord,
)
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.llm.messages import llm_message_text
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.nodes import COMPACT_SYSTEM_PROMPT
from austere.core.runtime.run import Run
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.context_eviction import (
    BIG_TEXT,
    FILLER_TEXT,
    CharCounter,
    _observation,
    _two_turn_store,
)
from tests.helpers.llm_messages import llm_from_dict, llm_text


class RecordingLLM:
    """记录每次调用的消息;compact 调用返回 <summary>,其余返回普通回复。"""

    def __init__(self):
        self.react_calls: list[list] = []
        self.compact_calls: list[list] = []

    async def generate_stream(self, messages, tools=None):
        if messages and llm_text(messages[0]) == COMPACT_SYSTEM_PROMPT:
            self.compact_calls.append(messages)
            yield StreamChunk(delta_type="text", text="<summary>short</summary>")
        else:
            self.react_calls.append(messages)
            yield StreamChunk(delta_type="text", text="done")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


def _react_graph(llm, *, llm_budget: int):
    executor = ToolExecutor(LocalToolProvider())
    counter = CharCounter()
    return build_react_graph(
        SingleModelRouter(llm),
        executor,
        llm_context=AdaptiveHistoryBuilder(token_budget=llm_budget, token_counter=counter, compact_threshold=0.5),
        compact_context=AdaptiveHistoryBuilder(
            token_budget=0,
            system_prompt=COMPACT_SYSTEM_PROMPT,
            task_message=COMPACT_TASK_MESSAGE,
            token_counter=counter,
        ),
    )


@pytest.mark.asyncio
async def test_gate_eviction_lands_marker_and_llm_sees_stub_view():
    llm = RecordingLLM()
    run = Run(id="run_evict_enough", history=_two_turn_store())
    await GraphEngine(max_auto_steps=10).run(_react_graph(llm, llm_budget=2000), run)

    # 淘汰足够 → 不跑 compact,llm 直接放行
    assert [step.node_id for step in run.state.steps] == ["gate", "llm", "human"]
    assert not llm.compact_calls
    # 标记落地,reason=auto
    markers = list(run.history.items(kind=HistoryItemKind.EVICTION))
    assert len(markers) == 1
    record = EvictionRecord.from_content(markers[0].content)
    assert record.reason == "auto"
    assert record.evicted_count == 1
    # llm 收到的是 stub 视图,原文不再进上下文
    seen = "\n".join(llm_message_text(m) for m in llm.react_calls[0])
    assert "[tool result evicted from context]" in seen
    assert BIG_TEXT not in seen
    # 淘汰事件带战果
    gate_events = [e for step in run.state.steps for e in step.events if e.payload.get("target")]
    assert gate_events[0].payload["eviction_count"] == 1
    assert gate_events[0].payload["eviction_tokens_saved"] > 0


@pytest.mark.asyncio
async def test_gate_insufficient_eviction_compacts_on_evicted_transcript():
    llm = RecordingLLM()
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "y" * 3000}))  # 不可淘汰
    history.append_tool_observation(_observation(BIG_TEXT, tool_call_id="c1"))
    history.append_message(llm_from_dict({"role": "user", "content": "task two"}))
    history.append_tool_observation(_observation(FILLER_TEXT, tool_call_id="c2"))  # 窗口填充,c1 出窗
    run = Run(id="run_evict_short", history=history)
    await GraphEngine(max_auto_steps=10).run(_react_graph(llm, llm_budget=1000), run)

    # 淘汰不够 → 第二级全量压缩仍然发生
    assert llm.compact_calls
    markers = list(run.history.items(kind=HistoryItemKind.EVICTION))
    assert len(markers) == 1
    # compact 的 flat transcript 用淘汰后视图
    transcript = "\n".join(llm_message_text(m) for m in llm.compact_calls[0])
    assert "[tool result evicted from context]" in transcript
    assert BIG_TEXT not in transcript
    assert len(list(run.history.items(kind=HistoryItemKind.SUMMARY))) == 1
    # 相邻性是跨层承重契约:gate 步只落这条 EVICTION,compact 步的第一笔
    # 就是 SUMMARY,中间没有其他写入方。app.subagent 的预算提醒 provider
    # (_context_pressure_count)靠这个相邻把"淘汰不足→全量压缩"识别为
    # 同一次撞线;在两者之间插入任何条目都会让首次撞线被误判成 repeated。
    items = list(run.history.items())
    eviction_index = next(i for i, item in enumerate(items) if item.kind == HistoryItemKind.EVICTION)
    assert items[eviction_index + 1].kind == HistoryItemKind.SUMMARY


@pytest.mark.asyncio
async def test_force_compact_keeps_full_compaction_semantics_without_marker():
    llm = RecordingLLM()
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "task one"}))
    history.append_tool_observation(_observation(BIG_TEXT, tool_call_id="c1"))
    history.append_message(llm_from_dict({"role": "user", "content": "task two"}))
    run = Run(id="run_force_compact", history=history)
    run.state.data["force_compact"] = True
    await GraphEngine(max_auto_steps=10).run(_react_graph(llm, llm_budget=1000), run)

    # force_compact 全量压缩,不落标记
    assert llm.compact_calls
    assert not list(run.history.items(kind=HistoryItemKind.EVICTION))
    assert len(list(run.history.items(kind=HistoryItemKind.SUMMARY))) == 1
