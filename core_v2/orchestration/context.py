from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from core_v2.context.builders.base import ContextBuilder
from core_v2.context.memory_store import ItemKind, MemoryStore
from core_v2.context.window import ContextWindow
from core_v2.runtime.run import RunState


BuildMessages = Callable[[MemoryStore, RunState, str | None], list[dict[str, Any]]]
BuildTools = Callable[[MemoryStore, RunState, str | None], list[dict[str, Any]] | None]


@dataclass(frozen=True)
class NodeContextPolicy:
    build_messages: BuildMessages
    build_tools: BuildTools | None = None


class GraphContextBuilder(ContextBuilder):
    def __init__(
        self,
        policies: dict[str, NodeContextPolicy],
        default_policy: NodeContextPolicy | None = None,
    ):
        self.policies = policies
        self.default_policy = default_policy or NodeContextPolicy(lambda _store, _state, _run_id: [])

    async def build(
        self,
        store: MemoryStore,
        *,
        node_id: str,
        state: RunState,
        run_id: str | None = None,
    ) -> ContextWindow:
        policy = self.policies.get(node_id, self.default_policy)
        tools = policy.build_tools(store, state, run_id) if policy.build_tools else None
        return ContextWindow(messages=policy.build_messages(store, state, run_id), tools=tools)


def _matches_run(item_run_id: str | None, run_id: str | None) -> bool:
    return run_id is None or item_run_id == run_id


def full_history_messages(
    store: MemoryStore,
    _state: RunState | None = None,
    _run_id: str | None = None,
) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    for item in store.items():
        if item.kind == ItemKind.MESSAGE:
            messages.append(item.content)
        elif item.kind == ItemKind.TOOL_RESULT:
            messages.append(item.content.to_message())
    return messages


def latest_user_text(store: MemoryStore) -> str:
    latest = ""
    for item in store.items(kind=ItemKind.MESSAGE):
        message = item.content
        if message.get("role") == "user":
            latest = str(message.get("content") or "")
    return latest


def latest_node_text(store: MemoryStore, node_id: str, run_id: str | None = None) -> str:
    latest = ""
    for item in store.items(kind=ItemKind.MESSAGE):
        if item.metadata.get("node_id") != node_id:
            continue
        if not _matches_run(item.metadata.get("run_id"), run_id):
            continue
        message = item.content
        if message.get("role") == "assistant":
            latest = str(message.get("content") or "")
    return latest


def latest_any_node_text(store: MemoryStore, node_ids: list[str], run_id: str | None = None) -> str:
    latest = ""
    node_set = set(node_ids)
    for item in store.items(kind=ItemKind.MESSAGE):
        if item.metadata.get("node_id") not in node_set:
            continue
        if not _matches_run(item.metadata.get("run_id"), run_id):
            continue
        message = item.content
        if message.get("role") == "assistant":
            latest = str(message.get("content") or "")
    return latest


def all_node_text(store: MemoryStore, node_id: str, run_id: str | None = None) -> str:
    chunks = []
    for item in store.items(kind=ItemKind.MESSAGE):
        if item.metadata.get("node_id") != node_id:
            continue
        if not _matches_run(item.metadata.get("run_id"), run_id):
            continue
        message = item.content
        if message.get("role") == "assistant" and message.get("content"):
            chunks.append(str(message["content"]))
    return "\n".join(chunks)


def phase_history_messages(
    store: MemoryStore,
    *,
    message_node_id: str,
    tool_node_id: str | None = None,
    after_latest_node_id: str | None = None,
    run_id: str | None = None,
) -> list[dict[str, Any]]:
    items = list(store.items())
    start = 0
    if after_latest_node_id:
        for index, item in enumerate(items):
            if item.metadata.get("node_id") != after_latest_node_id:
                continue
            if not _matches_run(item.metadata.get("run_id"), run_id):
                continue
            start = index + 1

    messages: list[dict[str, Any]] = []
    for item in items[start:]:
        node_id = item.metadata.get("node_id")
        item_run_id = item.metadata.get("run_id")
        if not _matches_run(item_run_id, run_id):
            continue
        if item.kind == ItemKind.MESSAGE and node_id == message_node_id:
            messages.append(item.content)
        elif item.kind == ItemKind.TOOL_RESULT and tool_node_id and node_id == tool_node_id:
            messages.append(item.content.to_message())
    return messages


def static_tools(tools: list[dict[str, Any]] | None) -> BuildTools:
    def build_tools(
        _store: MemoryStore,
        _state: RunState,
        _run_id: str | None = None,
    ) -> list[dict[str, Any]] | None:
        return tools

    return build_tools
