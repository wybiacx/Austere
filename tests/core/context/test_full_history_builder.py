from __future__ import annotations

import pytest

from austere.core.context import HistoryStore, TiktokenCounter
from austere.core.context.builders.full_history import FullHistoryBuilder
from tests.helpers.llm_messages import llm_from_dict


@pytest.mark.asyncio
async def test_m3_full_history_fills_estimated_tokens():
    counter = TiktokenCounter()
    builder = FullHistoryBuilder(token_counter=counter)
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    window = await builder.build(store, node_id="test", run_id="r1")
    assert window.estimated_tokens > 0
    assert window.truncation_report is not None
    assert window.truncation_report.original_tokens > 0
    assert window.truncation_report.strategy == "full_history"
