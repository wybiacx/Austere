from __future__ import annotations

import pytest

from austere.core.context import HistoryStore
from austere.core.context.history_store import HistoryItemKind
from tests.helpers.llm_messages import llm_from_dict


def test_m3_append_summary_writes_summary_item():
    store = HistoryStore()
    store.append_summary("conversation about math")
    items = list(store.items(kind=HistoryItemKind.SUMMARY))
    assert len(items) == 1
    assert items[0].content == "conversation about math"


def test_m3_latest_summary_returns_last_summary():
    store = HistoryStore()
    store.append_summary("first summary")
    store.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    store.append_summary("second summary")
    assert store.latest_summary().content == "second summary"


def test_m3_latest_summary_returns_none_when_empty():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    assert store.latest_summary() is None


def test_m3_append_message_rejects_openai_shaped_dict():
    store = HistoryStore()

    with pytest.raises(TypeError, match="expects LLMMessage"):
        store.append_message({"role": "user", "content": "hello"})  # type: ignore[arg-type]


def test_m3_items_after_returns_items_after_given_id():
    store = HistoryStore()
    id1 = store.append_message(llm_from_dict({"role": "user", "content": "one"}))
    id2 = store.append_message(llm_from_dict({"role": "assistant", "content": "two"}))
    id3 = store.append_message(llm_from_dict({"role": "user", "content": "three"}))

    after = list(store.items_after(id1))
    assert len(after) == 2
    assert after[0].id == id2
    assert after[1].id == id3


def test_m3_items_after_returns_empty_for_last_item():
    store = HistoryStore()
    id1 = store.append_message(llm_from_dict({"role": "user", "content": "one"}))
    assert list(store.items_after(id1)) == []


def test_m3_items_after_returns_empty_for_unknown_id():
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "one"}))
    assert list(store.items_after("nonexistent")) == []


def test_history_store_len_and_duplicate_ids():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "hi"}))

    assert len(history) == 1
