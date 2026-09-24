from __future__ import annotations

from collections.abc import Callable

from austere.core.context.builders.base import ContextBuilder
from austere.core.context.compaction import compact_trigger_tokens
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.context.token_counter import TokenCounter
from austere.core.context.window import ContextWindow, TruncationReport
from austere.core.llm.messages import (
    LLMMessage,
    LLMToolSchema,
    llm_message_text,
    tool_observation_to_llm_message,
)

BuildMessages = Callable[[HistoryStore, str | None], list[LLMMessage]]
BuildTools = Callable[[HistoryStore, str | None], list[LLMToolSchema] | None]


class PolicyContextBuilder(ContextBuilder):
    """Adapts build_messages / build_tools callables into a ContextBuilder."""

    def __init__(
        self,
        build_messages: BuildMessages,
        build_tools: BuildTools | None = None,
        *,
        token_counter: TokenCounter | None = None,
        token_budget: int = 0,
        compact_threshold: float = 0.9,
    ):
        self._build_messages = build_messages
        self._build_tools = build_tools
        self.token_counter = token_counter
        self.token_budget = token_budget
        self.compact_threshold = compact_threshold

    async def build(
        self,
        history: HistoryStore,
        *,
        node_id: str,
        run_id: str | None = None,
    ) -> ContextWindow:
        messages = self._build_messages(history, run_id)
        tools = self._build_tools(history, run_id) if self._build_tools else None
        tokens = self.token_counter.count(messages, tools) if self.token_counter else 0
        truncated = 0
        if self.token_budget > 0:
            budget_at = compact_trigger_tokens(self.token_budget, self.compact_threshold)
            truncated = max(tokens - budget_at, 0) if tokens > budget_at else 0
        return ContextWindow(
            llm_messages=messages,
            llm_tools=tools,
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
        _history: HistoryStore,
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
        history: HistoryStore,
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
        return await builder.build(history, node_id=node_id, run_id=run_id)


def _matches_run(item_run_id: str | None, run_id: str | None) -> bool:
    return run_id is None or item_run_id == run_id


def full_history_messages(
    history: HistoryStore,
    _run_id: str | None = None,
) -> list[LLMMessage]:
    return full_history_llm_messages(history, _run_id)


def full_history_llm_messages(
    history: HistoryStore,
    _run_id: str | None = None,
) -> list[LLMMessage]:
    messages: list[LLMMessage] = []
    for item in history.items():
        if item.kind == HistoryItemKind.MESSAGE:
            messages.append(item.content)
        elif item.kind == HistoryItemKind.TOOL_RESULT:
            messages.append(tool_observation_to_llm_message(item.content))
    return messages


def latest_user_text(history: HistoryStore) -> str:
    latest = ""
    for item in history.items(kind=HistoryItemKind.MESSAGE):
        message = item.content
        if message.role == "user":
            latest = llm_message_text(message)
    return latest


def latest_node_text(history: HistoryStore, node_id: str, run_id: str | None = None) -> str:
    latest = ""
    for item in history.items(kind=HistoryItemKind.MESSAGE):
        metadata = item.metadata
        if metadata.node_id != node_id:
            continue
        if not _matches_run(metadata.run_id, run_id):
            continue
        message = item.content
        if message.role == "assistant":
            latest = llm_message_text(message)
    return latest


def latest_any_node_text(history: HistoryStore, node_ids: list[str], run_id: str | None = None) -> str:
    latest = ""
    node_set = set(node_ids)
    for item in history.items(kind=HistoryItemKind.MESSAGE):
        metadata = item.metadata
        if metadata.node_id not in node_set:
            continue
        if not _matches_run(metadata.run_id, run_id):
            continue
        message = item.content
        if message.role == "assistant":
            latest = llm_message_text(message)
    return latest


def all_node_text(history: HistoryStore, node_id: str, run_id: str | None = None) -> str:
    chunks = []
    for item in history.items(kind=HistoryItemKind.MESSAGE):
        metadata = item.metadata
        if metadata.node_id != node_id:
            continue
        if not _matches_run(metadata.run_id, run_id):
            continue
        message = item.content
        if message.role == "assistant":
            text = llm_message_text(message)
            if text:
                chunks.append(text)
    return "\n".join(chunks)


def phase_history_messages(
    history: HistoryStore,
    *,
    message_node_id: str,
    tool_node_id: str | None = None,
    after_latest_node_id: str | None = None,
    run_id: str | None = None,
) -> list[LLMMessage]:
    items = list(history.items())
    start = 0
    if after_latest_node_id:
        for index, item in enumerate(items):
            metadata = item.metadata
            if metadata.node_id != after_latest_node_id:
                continue
            if not _matches_run(metadata.run_id, run_id):
                continue
            start = index + 1

    messages: list[LLMMessage] = []
    for item in items[start:]:
        metadata = item.metadata
        if not _matches_run(metadata.run_id, run_id):
            continue
        if item.kind == HistoryItemKind.MESSAGE and metadata.node_id == message_node_id:
            messages.append(item.content)
        elif item.kind == HistoryItemKind.TOOL_RESULT and tool_node_id and metadata.node_id == tool_node_id:
            messages.append(tool_observation_to_llm_message(item.content))
    return messages


def static_tools(tools: list[LLMToolSchema] | None) -> BuildTools:
    def build_tools(
        _history: HistoryStore,
        _run_id: str | None = None,
    ) -> list[LLMToolSchema] | None:
        return tools

    return build_tools
