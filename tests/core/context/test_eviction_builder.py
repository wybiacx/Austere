from __future__ import annotations

import pytest

from austere.core.context.builders.adaptive import COMPACT_TASK_MESSAGE, AdaptiveHistoryBuilder
from austere.core.context.eviction import (
    EvictionRecord,
)
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.llm.messages import llm_message_text
from tests.helpers.context_eviction import (
    BIG_TEXT,
    FILLER_TEXT,
    CharCounter,
    _observation,
    _two_turn_store,
)
from tests.helpers.llm_messages import llm_from_dict


@pytest.mark.asyncio
async def test_builder_no_suggestion_under_trigger():
    builder = AdaptiveHistoryBuilder(token_budget=100000, token_counter=CharCounter(), compact_threshold=0.5)
    window = await builder.build(_two_turn_store(), node_id="gate")
    report = window.truncation_report
    assert report.eviction_suggestion is None
    assert report.overflow_tokens == 0
    assert report.final_tokens == report.original_tokens


@pytest.mark.asyncio
async def test_builder_proposes_eviction_over_trigger_and_reports_post_eviction_overflow():
    # budget_at = 1000,原文 ~2616 chars 超线;豁免窗口 500 罩住尾部填充 c2,
    # 上一 turn 的 c1 是候选,淘汰后降回线下
    builder = AdaptiveHistoryBuilder(token_budget=2000, token_counter=CharCounter(), compact_threshold=0.5)
    store = _two_turn_store()
    window = await builder.build(store, node_id="gate")
    report = window.truncation_report
    suggestion = report.eviction_suggestion
    assert suggestion is not None
    assert suggestion.reason == "auto"
    assert suggestion.evicted_count == 1
    floor_item = store.get(suggestion.floor_item_id)
    assert floor_item.kind == HistoryItemKind.TOOL_RESULT
    # overflow 按试算淘汰后计:淘汰足够 → 0,gate 会放行给 llm
    assert report.overflow_tokens == 0
    assert report.final_tokens == report.original_tokens - suggestion.tokens_saved
    # 窗口本身仍是原文(试算只是建议,标记落地后下次 build 才生效)
    assert window.estimated_tokens == report.original_tokens


@pytest.mark.asyncio
async def test_builder_exempts_tail_window_results():
    builder = AdaptiveHistoryBuilder(token_budget=1000, token_counter=CharCounter(), compact_threshold=0.5)
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "only turn"}))
    store.append_tool_observation(_observation(BIG_TEXT, tool_call_id="c1"))
    window = await builder.build(store, node_id="gate")
    report = window.truncation_report
    # 唯一的大结果是最新条目(straddler 计入豁免)→ 无建议,overflow 如实上报
    assert report.eviction_suggestion is None
    assert report.overflow_tokens > 0


@pytest.mark.asyncio
async def test_builder_evicts_older_results_within_single_turn():
    # 豁免是尾部窗口而非整个当前 turn:单 prompt 长工具循环(无历史轮次)
    # 也能淘汰 turn 早期的旧结果,最新结果保持原文
    builder = AdaptiveHistoryBuilder(token_budget=2000, token_counter=CharCounter(), compact_threshold=0.5)
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "one long task"}))
    for call_id in ("c1", "c2", "c3"):
        store.append_tool_observation(_observation(BIG_TEXT, tool_call_id=call_id))
    window = await builder.build(store, node_id="gate")
    suggestion = window.truncation_report.eviction_suggestion
    assert suggestion is not None
    # 豁免窗口 500 罩住最新的 c3(straddler);floor 落在 c2
    items = list(store.items())
    assert suggestion.floor_item_id == items[2].id
    assert suggestion.evicted_count == 2


@pytest.mark.asyncio
async def test_builder_insufficient_eviction_still_overflows():
    builder = AdaptiveHistoryBuilder(token_budget=1000, token_counter=CharCounter(), compact_threshold=0.5)
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "x" * 3000}))  # 不可淘汰的大 user 消息
    store.append_tool_observation(_observation(BIG_TEXT, tool_call_id="c1"))
    store.append_message(llm_from_dict({"role": "user", "content": "task two"}))
    store.append_tool_observation(_observation(FILLER_TEXT, tool_call_id="c2"))  # 窗口填充,c1 出窗
    window = await builder.build(store, node_id="gate")
    report = window.truncation_report
    suggestion = report.eviction_suggestion
    assert suggestion is not None  # 能淘汰的都淘汰
    assert report.overflow_tokens > 0  # 但仍超线 → 落到第二级 LLM 压缩


@pytest.mark.asyncio
async def test_builder_zero_budget_disables_tiering():
    builder = AdaptiveHistoryBuilder(token_budget=0, token_counter=CharCounter())
    window = await builder.build(_two_turn_store(), node_id="gate")
    assert window.truncation_report.eviction_suggestion is None
    assert window.truncation_report.overflow_tokens == 0


@pytest.mark.asyncio
async def test_builder_applies_landed_marker_to_llm_projection():
    store = _two_turn_store()
    floor_id = next(item.id for item in store.items() if item.kind == HistoryItemKind.TOOL_RESULT)
    record = EvictionRecord(floor_item_id=floor_id, reason="auto", evicted_count=1, tokens_saved=100)
    store.append_eviction(record.to_content())
    builder = AdaptiveHistoryBuilder(token_budget=0, token_counter=CharCounter())
    window = await builder.build(store, node_id="llm")
    tool_messages = [m for m in window.llm_messages if m.role == "tool"]
    assert len(tool_messages) == 2
    assert "[tool result evicted from context]" in llm_message_text(tool_messages[0])
    assert BIG_TEXT not in llm_message_text(tool_messages[0])
    assert FILLER_TEXT in llm_message_text(tool_messages[1])  # floor 之后保留原文


@pytest.mark.asyncio
async def test_builder_flat_transcript_uses_evicted_view_without_proposing():
    store = _two_turn_store()
    floor_id = next(item.id for item in store.items() if item.kind == HistoryItemKind.TOOL_RESULT)
    record = EvictionRecord(floor_item_id=floor_id, reason="auto", evicted_count=1, tokens_saved=100)
    store.append_eviction(record.to_content())
    builder = AdaptiveHistoryBuilder(
        token_budget=100,  # 深度超线
        token_counter=CharCounter(),
        compact_threshold=0.5,
        task_message=COMPACT_TASK_MESSAGE,  # flat transcript 模式
    )
    window = await builder.build(store, node_id="compact")
    report = window.truncation_report
    assert report.eviction_suggestion is None  # flat 模式只应用,不试算
    transcript = "\n".join(llm_message_text(m) for m in window.llm_messages)
    assert "[tool result evicted from context]" in transcript
    assert BIG_TEXT not in transcript
