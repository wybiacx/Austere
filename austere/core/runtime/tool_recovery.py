from __future__ import annotations

from typing import Any

RECOVERED_TOOL_STOP_AFTER_BATCH_KEY = "recovered_tool_stop_after_batch_node_ids"


def mark_recovered_stop_after_batch(state: Any, node_id: str) -> None:
    """Ask the tool node `node_id` to stop the graph after its next batch."""
    node_ids = state.data.get(RECOVERED_TOOL_STOP_AFTER_BATCH_KEY)
    if not isinstance(node_ids, list):
        node_ids = []
    if node_id not in node_ids:
        node_ids.append(node_id)
    state.data[RECOVERED_TOOL_STOP_AFTER_BATCH_KEY] = node_ids


def consume_recovered_stop_after_batch(state: Any, node_id: str) -> bool:
    """Remove `node_id`'s stop request; True when one was pending."""
    node_ids = state.data.get(RECOVERED_TOOL_STOP_AFTER_BATCH_KEY)
    if not isinstance(node_ids, list) or node_id not in node_ids:
        return False
    remaining = [pending for pending in node_ids if pending != node_id]
    if remaining:
        state.data[RECOVERED_TOOL_STOP_AFTER_BATCH_KEY] = remaining
    else:
        state.data.pop(RECOVERED_TOOL_STOP_AFTER_BATCH_KEY, None)
    return True


def clear_recovered_stop_after_batch(state: Any) -> None:
    state.data.pop(RECOVERED_TOOL_STOP_AFTER_BATCH_KEY, None)
