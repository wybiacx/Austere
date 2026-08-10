from __future__ import annotations

from austere.core.context.eviction import (
    EVICTION_MIN_CHARS,
)
from austere.core.context.history_store import HistoryStore
from austere.core.llm.messages import llm_message_text
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import PersistedToolOutput, ToolResult, ToolResultOutput
from tests.helpers.llm_messages import llm_from_dict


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
