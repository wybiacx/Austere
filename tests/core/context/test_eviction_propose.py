from __future__ import annotations

from austere.core.context.eviction import (
    EvictionRecord,
    apply_evictions,
    exempt_tail_boundary,
    propose_eviction,
)
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from tests.helpers.context_eviction import (
    BIG_TEXT,
    SMALL_TEXT,
    _observation,
    _store_with,
)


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
