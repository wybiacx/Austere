from __future__ import annotations

from collections.abc import Callable
from typing import Any

from austere.core.context.builders.base import ContextBuilder
from austere.core.context.memory_store import ItemKind, MemoryStore
from austere.core.context.token_counter import TokenCounter
from austere.core.context.window import ContextWindow, TruncationReport
from austere.core.llm.messages import (
    LLMMessage,
    normalize_message,
    normalize_tools,
    tool_observation_to_llm_message,
)

BuildMessages = Callable[[MemoryStore, str | None], list[dict[str, Any]]]
BuildTools = Callable[[MemoryStore, str | None], list[dict[str, Any]] | None]


class PolicyContextBuilder(ContextBuilder):
    """Adapts build_messages / build_tools callables into a ContextBuilder."""

    def __init__(
        self,
        build_messages: BuildMessages,
        build_tools: BuildTools | None = None,
        *,
        token_counter: TokenCounter | None = None,
        token_budget: int = 0,
        compact_threshold: float = 0.8,
    ):
        self._build_messages = build_messages
        self._build_tools = build_tools
        self.token_counter = token_counter
        self.token_budget = token_budget
        self.compact_threshold = compact_threshold

    async def build(
        self,
        store: MemoryStore,
        *,
        node_id: str,
        run_id: str | None = None,
    ) -> ContextWindow:
        messages = self._build_messages(store, run_id)
        tools = self._build_tools(store, run_id) if self._build_tools else None
        llm_messages = [
            message if isinstance(message, LLMMessage) else normalize_message(message)
            for message in messages
        ]
        llm_tools = normalize_tools(tools) if tools is not None else None
        tokens = self.token_counter.count(llm_messages, llm_tools) if self.token_counter else 0
        truncated = 0
        if self.token_budget > 0:
            budget_at = int(self.token_budget * self.compact_threshold)
            truncated = max(tokens - budget_at, 0) if tokens > budget_at else 0
        return ContextWindow(
            llm_messages=llm_messages,
            llm_tools=llm_tools,
            estimated_tokens=tokens,
            truncation_report=TruncationReport(
                original_tokens=tokens,
                final_tokens=tokens,
                overflow_tokens=truncated,
                strategy="policy",
            ),
        )


class NullContextBuilder(ContextBuilder):
    """Returns an empty context window. Use for nodes that don't consume context."""

    async def build(
        self,
        _store: MemoryStore,
        *,
        node_id: str,
        run_id: str | None = None,
    ) -> ContextWindow:
        return ContextWindow(llm_messages=[])


class DispatchContextBuilder(ContextBuilder):
    """Dispatch to per-node ContextBuilder instances by node_id."""

    def __init__(
        self,
        builders: dict[str, ContextBuilder],
        default: ContextBuilder | None = None,
    ):
        self.builders = builders
        self.default = default

    async def build(
        self,
        store: MemoryStore,
        *,
        node_id: str,
        run_id: str | None = None,
    ) -> ContextWindow:
        builder = self.builders.get(node_id, self.default)
        if builder is None:
            raise KeyError(
                f"DispatchContextBuilder: no context builder registered for node {node_id!r}. "
                "Register a builder explicitly (use NullContextBuilder for nodes that "
                "don't consume context) or pass default=... to allow fallback."
            )
        return await builder.build(store, node_id=node_id, run_id=run_id)


def _matches_run(item_run_id: str | None, run_id: str | None) -> bool:
    return run_id is None or item_run_id == run_id


def full_history_messages(
    store: MemoryStore,
    _run_id: str | None = None,
) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    for item in store.items():
        if item.kind == ItemKind.MESSAGE:
            messages.append(item.content)
        elif item.kind == ItemKind.TOOL_RESULT:
            messages.append(item.content.to_message())
    return messages


def full_history_llm_messages(
    store: MemoryStore,
    _run_id: str | None = None,
) -> list[LLMMessage]:
    messages: list[LLMMessage] = []
    for item in store.items():
        if item.kind == ItemKind.MESSAGE:
            messages.append(item.content if isinstance(item.content, LLMMessage) else normalize_message(item.content))
        elif item.kind == ItemKind.TOOL_RESULT:
            messages.append(tool_observation_to_llm_message(item.content))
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
        _run_id: str | None = None,
    ) -> list[dict[str, Any]] | None:
        return tools

    return build_tools
