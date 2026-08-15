from __future__ import annotations

from austere.core.context.eviction import (
    EvictionRecord,
    apply_evictions,
)
from austere.core.context.history_store import HistoryStore
from tests.helpers.context_eviction import (
    BIG_TEXT,
    SMALL_TEXT,
    _observation,
    _store_with,
)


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
    _, items = _store_with(
        ("tool", _observation(BIG_TEXT)),
    )
    store = HistoryStore()
    for item in items:
        store.append(item)
    marker = EvictionRecord(floor_item_id="missing-id", reason="auto", evicted_count=1, tokens_saved=10)
    store.append_eviction(marker.to_content())
    applied = apply_evictions(list(store.items()))
    assert applied[0].content.result.text == BIG_TEXT  # 原样返回


def test_apply_ignores_garbage_marker_content():
    _, items = _store_with(
        ("tool", _observation(BIG_TEXT)),
    )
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
    _, items = _store_with(
        ("tool", _observation(BIG_TEXT)),
    )
    applied = apply_evictions(items)
    assert applied == items
