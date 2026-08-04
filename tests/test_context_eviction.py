from __future__ import annotations

import pytest

from austere.core.agents import build_react_graph
from austere.core.artifacts import ArtifactRef
from austere.core.context.builders.adaptive import COMPACT_TASK_MESSAGE, AdaptiveHistoryBuilder
from austere.core.context.eviction import (
    EVICTION_MIN_CHARS,
    EvictionRecord,
    apply_evictions,
    exempt_tail_boundary,
    is_eviction_eligible,
    propose_eviction,
    stub_tool_observation,
)
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.llm.messages import llm_message_text, tool_observation_content
from austere.core.orchestration.engine import GraphEngine
from austere.core.orchestration.nodes import COMPACT_SYSTEM_PROMPT
from austere.core.persistence.codec import _decode_history_item, _encode_history_item
from austere.core.runtime.run import Run
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import PersistedToolOutput, ToolResult, ToolResultOutput
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider
from tests.llm_helpers import llm_from_dict, llm_text


def _observation(
    text: str,
    *,
    tool_call_id: str = "call-1",
    tool_name: str = "bash",
    persisted: PersistedToolOutput | None = None,
    exit_code: int | None = None,
) -> ToolObservation:
    return ToolObservation(
        tool_call_id=tool_call_id,
        tool_name=tool_name,
        arguments={"command": "cat big.log"},
        result=ToolResult(
            status="ok",
            text=text,
            exit_code=exit_code,
            output=ToolResultOutput(persisted=persisted),
        ),
        invocation_id="inv-1",
    )


def _store_with(*entries) -> tuple[HistoryStore, list]:
    """entries: ("user"|"tool"|"eviction", payload)。返回 (store, items 列表)。"""
    store = HistoryStore()
    for kind, payload in entries:
        if kind == "user":
            store.append_message(llm_from_dict({"role": "user", "content": payload}))
        elif kind == "tool":
            store.append_tool_observation(payload)
        elif kind == "eviction":
            store.append_eviction(payload)
        else:
            raise AssertionError(kind)
    return store, list(store.items())


BIG_TEXT = "x" * EVICTION_MIN_CHARS
SMALL_TEXT = "x" * (EVICTION_MIN_CHARS - 1)
FILLER_TEXT = "f" * 600  # 不合格的小结果,用作尾部豁免窗口的填充


# ── 合格性 ────────────────────────────────────────────────────────────────────


def test_eligibility_requires_tool_result_at_min_chars():
    _, items = _store_with(
        ("user", "hello " + BIG_TEXT),
        ("tool", _observation(SMALL_TEXT)),
        ("tool", _observation(BIG_TEXT)),
    )
    assert not is_eviction_eligible(items[0])  # MESSAGE,再大也不合格
    assert not is_eviction_eligible(items[1])  # 小结果受保护
    assert is_eviction_eligible(items[2])


def test_eligibility_ignores_artifact_lines_so_stubs_stay_below_line():
    # 合格线只看 result.text:stub 也只替换 text、保留 artifact 行。若计入
    # artifact 行,artifact 撑线的条目 stub 后仍合格且 stub 投影更大,
    # flip-once 失效。
    def _with_artifacts(observation: ToolObservation) -> ToolObservation:
        for i in range(60):
            observation.result.artifacts.append(
                ArtifactRef(id=f"a{i}", name=f"shot-{i}.png", uri=f"austere://artifacts/shot-{i}.png")
            )
        return observation

    artifact_heavy = _with_artifacts(_observation("captured screenshots, see artifacts"))
    store = HistoryStore()
    store.append_tool_observation(artifact_heavy)
    item = next(store.items())
    assert len(tool_observation_content(artifact_heavy)) >= EVICTION_MIN_CHARS  # 投影确实超线
    assert not is_eviction_eligible(item)  # 但 text 短 → 不合格(stub 帮不上忙)

    # flip-once 回归:大 text + artifact 的合格条目,stub 后必然跌破合格线
    big = _with_artifacts(_observation(BIG_TEXT))
    store2 = HistoryStore()
    store2.append_tool_observation(big)
    assert is_eviction_eligible(next(store2.items()))
    store3 = HistoryStore()
    store3.append_tool_observation(stub_tool_observation(big))
    assert not is_eviction_eligible(next(store3.items()))


# ── stub ──────────────────────────────────────────────────────────────────────


def test_stub_is_deterministic_and_preserves_pairing_fields():
    observation = _observation(BIG_TEXT, exit_code=0)
    stub_a = stub_tool_observation(observation)
    stub_b = stub_tool_observation(observation)
    assert stub_a.result.text == stub_b.result.text  # 确定性,无时间戳
    assert stub_a.tool_call_id == observation.tool_call_id
    assert stub_a.tool_name == observation.tool_name
    assert stub_a.arguments == observation.arguments
    assert stub_a.invocation_id == observation.invocation_id
    assert stub_a.result.status == "ok"
    assert stub_a.result.exit_code == 0
    assert "bash" in stub_a.result.text
    assert f"original_chars={len(BIG_TEXT)}" in stub_a.result.text
    assert len(stub_a.result.text) < EVICTION_MIN_CHARS
    # 原 observation 不被 mutate
    assert observation.result.text == BIG_TEXT


def test_stub_points_at_persisted_uri_when_available():
    persisted = PersistedToolOutput(
        path="/runs/r1/objects/x", uri="austere://tool-output/x", chars=90000, sha256="deadbeef"
    )
    stub = stub_tool_observation(_observation(BIG_TEXT, persisted=persisted))
    assert "austere://tool-output/x" in stub.result.text
    assert "read_file" in stub.result.text


def test_stub_gives_degraded_guidance_without_uri():
    stub = stub_tool_observation(_observation(BIG_TEXT))
    assert "austere://" not in stub.result.text
    assert "re-run the tool" in stub.result.text


def test_stub_keeps_artifacts_for_projection():
    observation = _observation(BIG_TEXT)
    observation.result.artifacts.append(ArtifactRef(id="a1", name="report.txt", kind="file"))
    stub = stub_tool_observation(observation)
    assert stub.result.artifacts == observation.result.artifacts
    assert "report.txt" in tool_observation_content(stub)


# ── apply ─────────────────────────────────────────────────────────────────────


def test_apply_stubs_eligible_items_up_to_floor_only():
    _, items = _store_with(
        ("tool", _observation(BIG_TEXT, tool_call_id="c1")),
        ("tool", _observation(SMALL_TEXT, tool_call_id="c2")),
        ("tool", _observation(BIG_TEXT, tool_call_id="c3")),
        ("tool", _observation(BIG_TEXT, tool_call_id="c4")),
    )
    floor_id = items[2].id
    marker = EvictionRecord(floor_item_id=floor_id, reason="auto", evicted_count=2, tokens_saved=100)
    store, _ = _store_with()
    for item in items:
        store.append(item)
    store.append_eviction(marker.to_content())
    applied = apply_evictions(list(store.items()))
    assert applied[0].content.result.text != BIG_TEXT  # stubbed
    assert applied[1].content.result.text == SMALL_TEXT  # 不合格,保留
    assert applied[2].content.result.text != BIG_TEXT  # floor 自身 stubbed
    assert applied[3].content.result.text == BIG_TEXT  # floor 之后保留
    # id 与 metadata 不变,只换 content
    assert [item.id for item in applied[:4]] == [item.id for item in items]
    assert applied[0].metadata is items[0].metadata


def test_apply_latest_marker_wins():
    _, items = _store_with(
        ("tool", _observation(BIG_TEXT, tool_call_id="c1")),
        ("tool", _observation(BIG_TEXT, tool_call_id="c2")),
    )
    store = HistoryStore()
    for item in items:
        store.append(item)
    old = EvictionRecord(floor_item_id=items[0].id, reason="auto", evicted_count=1, tokens_saved=10)
    new = EvictionRecord(floor_item_id=items[1].id, reason="auto", evicted_count=2, tokens_saved=20)
    store.append_eviction(old.to_content())
    store.append_eviction(new.to_content())
    applied = apply_evictions(list(store.items()))
    assert applied[0].content.result.text != BIG_TEXT
    assert applied[1].content.result.text != BIG_TEXT  # 新标记的 floor 生效


def test_apply_fails_closed_when_floor_out_of_range():
    _, items = _store_with(("tool", _observation(BIG_TEXT)),)
    store = HistoryStore()
    for item in items:
        store.append(item)
    marker = EvictionRecord(floor_item_id="missing-id", reason="auto", evicted_count=1, tokens_saved=10)
    store.append_eviction(marker.to_content())
    applied = apply_evictions(list(store.items()))
    assert applied[0].content.result.text == BIG_TEXT  # 原样返回


def test_apply_ignores_garbage_marker_content():
    _, items = _store_with(("tool", _observation(BIG_TEXT)),)
    store = HistoryStore()
    for item in items:
        store.append(item)
    store.append_eviction({"nonsense": True})
    applied = apply_evictions(list(store.items()))
    assert applied[0].content.result.text == BIG_TEXT


def test_apply_keeps_last_parseable_marker_when_newer_one_is_garbage():
    # 损坏的新标记不会让已生效的旧标记失效:整体放弃会把已 stub 的条目
    # 在投影里复活,前缀突变打穿 prompt cache;沿用旧 floor 只是"少淘汰",
    # 是新标记效果的子集,下次撞线会重新试算。
    _, items = _store_with(
        ("tool", _observation(BIG_TEXT, tool_call_id="c1")),
        ("tool", _observation(BIG_TEXT, tool_call_id="c2")),
    )
    store = HistoryStore()
    for item in items:
        store.append(item)
    old = EvictionRecord(floor_item_id=items[0].id, reason="auto", evicted_count=1, tokens_saved=10)
    store.append_eviction(old.to_content())
    store.append_eviction({"floor_item_id": items[1].id, "reason": "bogus"})
    applied = apply_evictions(list(store.items()))
    assert applied[0].content.result.text != BIG_TEXT  # 旧 floor 仍生效
    assert applied[1].content.result.text == BIG_TEXT  # 损坏标记的 floor 不生效


def test_apply_without_marker_returns_items_unchanged():
    _, items = _store_with(("tool", _observation(BIG_TEXT)),)
    applied = apply_evictions(items)
    assert applied == items


# ── propose ───────────────────────────────────────────────────────────────────


def test_propose_returns_none_without_candidates():
    _, items = _store_with(("user", "hi"), ("tool", _observation(SMALL_TEXT)))
    record = propose_eviction(
        items, saving_for=lambda _: 100, current_tokens=1000, target_tokens=500, reason="auto"
    )
    assert record is None


def test_propose_stops_at_target_oldest_first():
    _, items = _store_with(
        ("tool", _observation(BIG_TEXT, tool_call_id="c1")),
        ("tool", _observation(BIG_TEXT, tool_call_id="c2")),
        ("tool", _observation(BIG_TEXT, tool_call_id="c3")),
    )
    record = propose_eviction(
        items, saving_for=lambda _: 300, current_tokens=1000, target_tokens=500, reason="auto"
    )
    # 300*2 = 600 → 1000-600=400 <= 500,floor 落在第二条
    assert record == EvictionRecord(
        floor_item_id=items[1].id, reason="auto", evicted_count=2, tokens_saved=600
    )


def test_propose_respects_exempt_boundary():
    _, items = _store_with(
        ("tool", _observation(BIG_TEXT, tool_call_id="c1")),
        ("user", "next task"),
        ("tool", _observation(BIG_TEXT, tool_call_id="c2")),
    )
    record = propose_eviction(
        items,
        saving_for=lambda _: 10,
        current_tokens=1000,
        target_tokens=0,
        exempt_from_index=1,  # 下标 1 起豁免(边界由调用方按尾部窗口计算)
        reason="auto",
    )
    assert record == EvictionRecord(
        floor_item_id=items[0].id, reason="auto", evicted_count=1, tokens_saved=10
    )


# ── 尾部豁免边界 ──────────────────────────────────────────────────────────────


def test_exempt_tail_boundary_includes_straddler():
    _, items = _store_with(
        ("tool", _observation(BIG_TEXT, tool_call_id="c1")),
        ("tool", _observation(BIG_TEXT, tool_call_id="c2")),
        ("tool", _observation(BIG_TEXT, tool_call_id="c3")),
    )
    # 尾部累计:c3=100 ≤ 150;c2 累计 200 > 150 → c2 是 straddler,计入豁免
    assert exempt_tail_boundary(items, size_for=lambda _: 100, exempt_budget=150) == 1


def test_exempt_tail_boundary_all_fits_returns_zero():
    _, items = _store_with(
        ("tool", _observation(BIG_TEXT, tool_call_id="c1")),
        ("tool", _observation(BIG_TEXT, tool_call_id="c2")),
    )
    assert exempt_tail_boundary(items, size_for=lambda _: 10, exempt_budget=1000) == 0
    assert exempt_tail_boundary([], size_for=lambda _: 10, exempt_budget=1000) == 0


def test_exempt_tail_boundary_zero_size_items_do_not_consume_window():
    # 不投影的条目(EVICTION 标记等)size 为 0,不推进窗口累计
    _, items = _store_with(
        ("tool", _observation(BIG_TEXT, tool_call_id="c1")),
        ("tool", _observation(BIG_TEXT, tool_call_id="c2")),
        ("tool", _observation(BIG_TEXT, tool_call_id="c3")),
        ("eviction", {"floor_item_id": "f", "reason": "auto", "evicted_count": 0, "tokens_saved": 0}),
    )

    def size_for(item):
        return 0 if item.kind == HistoryItemKind.EVICTION else 1000

    # marker 不占窗口:c3 进窗(1000 ≤ 1500),c2 是 straddler(2000 > 1500)
    assert exempt_tail_boundary(items, size_for=size_for, exempt_budget=1500) == 1


def test_propose_unreachable_target_evicts_all_candidates():
    _, items = _store_with(
        ("tool", _observation(BIG_TEXT, tool_call_id="c1")),
        ("tool", _observation(BIG_TEXT, tool_call_id="c2")),
    )
    record = propose_eviction(
        items, saving_for=lambda _: 10, current_tokens=10000, target_tokens=100, reason="manual"
    )
    assert record == EvictionRecord(
        floor_item_id=items[1].id, reason="manual", evicted_count=2, tokens_saved=20
    )


def test_propose_on_applied_view_moves_floor_monotonically():
    # flip-once 结构性保证:旧 floor 之前的条目已 stub、不再合格,
    # 二次试算的候选只会在旧 floor 之后。
    _, items = _store_with(
        ("tool", _observation(BIG_TEXT, tool_call_id="c1")),
        ("tool", _observation(BIG_TEXT, tool_call_id="c2")),
    )
    store = HistoryStore()
    for item in items:
        store.append(item)
    first = EvictionRecord(floor_item_id=items[0].id, reason="auto", evicted_count=1, tokens_saved=10)
    store.append_eviction(first.to_content())
    applied = apply_evictions(list(store.items()))
    second = propose_eviction(
        applied, saving_for=lambda _: 10, current_tokens=1000, target_tokens=0, reason="auto"
    )
    assert second is not None
    assert second.floor_item_id == items[1].id


# ── record 编解码与持久化 ─────────────────────────────────────────────────────


def test_record_content_roundtrip():
    record = EvictionRecord(floor_item_id="f1", reason="manual", evicted_count=3, tokens_saved=4500)
    assert EvictionRecord.from_content(record.to_content()) == record
    assert EvictionRecord.from_content(None) is None
    assert EvictionRecord.from_content({"floor_item_id": "", "reason": "auto"}) is None
    assert EvictionRecord.from_content({"floor_item_id": "f", "reason": "bogus"}) is None


def test_eviction_item_survives_codec_roundtrip():
    store = HistoryStore()
    record = EvictionRecord(floor_item_id="f1", reason="auto", evicted_count=2, tokens_saved=800)
    store.append_eviction(record.to_content())
    item = next(store.items())
    decoded = _decode_history_item(_encode_history_item(item))
    assert decoded.kind == HistoryItemKind.EVICTION
    assert decoded.id == item.id
    assert EvictionRecord.from_content(decoded.content) == record


# ── builder 集成 ──────────────────────────────────────────────────────────────


class CharCounter:
    """确定性字符计数,便于精确断言(TokenCounter 协议)。"""

    def count(self, messages, tools=None, *, include_image_payload=True):
        return sum(len(llm_message_text(message)) for message in messages)


def _two_turn_store() -> HistoryStore:
    """上一 turn 有一条大工具结果;当前 turn 已产出一条小结果作尾部窗口
    填充,让上一 turn 的大结果落到豁免窗口之外、成为候选。"""
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "task one"}))
    store.append_tool_observation(_observation(BIG_TEXT, tool_call_id="c1"))
    store.append_message(llm_from_dict({"role": "user", "content": "task two"}))
    store.append_tool_observation(_observation(FILLER_TEXT, tool_call_id="c2"))
    return store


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


# ── gate → engine 端到端 ──────────────────────────────────────────────────────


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
        llm_context=AdaptiveHistoryBuilder(
            token_budget=llm_budget, token_counter=counter, compact_threshold=0.5
        ),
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
