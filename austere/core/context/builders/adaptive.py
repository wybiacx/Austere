from __future__ import annotations

import json
from dataclasses import replace

from austere.core.context.builders.base import ContextBuilder
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.context.token_counter import TokenCounter
from austere.core.context.window import ContextWindow, TruncationReport
from austere.core.llm.messages import (
    ImageBlock,
    LLMMessage,
    LLMToolSchema,
    TextBlock,
    llm_message_text,
    tool_observation_to_llm_message,
)
from austere.core.prompts.assembler import PromptAssembler
from austere.core.prompts.catalog import COMPACT_SYSTEM_PROMPT, COMPACT_TASK_MESSAGE, SUMMARY_HEADER
from austere.core.prompts.model import PromptLayer, PromptProfile

__all__ = [
    "COMPACT_SYSTEM_PROMPT",
    "COMPACT_TASK_MESSAGE",
    "SUMMARY_HEADER",
    "AdaptiveHistoryBuilder",
]


def _project_items(
    items,
    *,
    prefix_messages: list[LLMMessage] | None = None,
) -> list[LLMMessage]:
    messages: list[LLMMessage] = []
    reminder_flags: list[bool] = []
    for item in items:
        if item.kind == HistoryItemKind.MESSAGE:
            messages.append(item.content)
            reminder_flags.append(item.metadata.system_reminder)
        elif item.kind == HistoryItemKind.TOOL_RESULT:
            messages.append(tool_observation_to_llm_message(item.content))
            reminder_flags.append(False)

    prefix = prefix_messages or []
    indexed_messages = [*prefix, *messages]
    message_offset = len(prefix)
    # System reminders are user-role but never count as the "current" user
    # message, otherwise a reminder appended after the real user message
    # would demote it to historical and strip its image attachments.
    reminder_indexes = frozenset(
        index + message_offset for index, is_reminder in enumerate(reminder_flags) if is_reminder
    )
    current_user_index = _latest_user_index(indexed_messages, skip_indexes=reminder_indexes)

    projected: list[LLMMessage] = []
    for index, message in enumerate(messages):
        if _is_historical_user_message_with_attachments(message, index + message_offset, current_user_index):
            message = _strip_image_blocks(message)
        if _is_legal_llm_message(message):
            projected.append(message)
    return projected


def _is_historical_user_message_with_attachments(
    message: LLMMessage,
    index: int,
    current_user_index: int | None,
) -> bool:
    return current_user_index is not None and index < current_user_index and message.role == "user"


def _strip_image_blocks(message: LLMMessage) -> LLMMessage:
    content = [block for block in message.content if not isinstance(block, ImageBlock)]
    if len(content) == len(message.content):
        return message
    return replace(message, content=content)


def _latest_user_index(
    messages: list[LLMMessage],
    *,
    skip_indexes: frozenset[int] = frozenset(),
) -> int | None:
    for index in range(len(messages) - 1, -1, -1):
        if index in skip_indexes:
            continue
        if messages[index].role == "user":
            return index
    return None


def _is_legal_llm_message(message: LLMMessage) -> bool:
    if message.role != "assistant":
        return True
    return bool(message.content) or bool(message.tool_calls)


TRANSCRIPT_OPEN = "<transcript>"
TRANSCRIPT_CLOSE = "</transcript>"


def _fence_transcript(text: str) -> str:
    """Wrap the flat transcript in explicit data delimiters.

    A bare transcript reads like a live conversation, and its tail can derail
    the compactor: an unanswered question or imperative text near the end
    pulls the model into continuing the dialog instead of compressing it (a
    transcript-embedded instruction wins the role contest). The fence marks
    the whole block as data; the compact prompts tell the model that nothing
    inside it is addressed to it. A literal closing tag inside the
    conversation content is defused so it cannot end the fence early.
    """
    body = text.replace(TRANSCRIPT_CLOSE, "[/transcript]")
    return f"{TRANSCRIPT_OPEN}\n{body}\n{TRANSCRIPT_CLOSE}"


def _flatten_items(items) -> str:
    """Convert history items into a flat text transcript for compaction."""
    lines: list[str] = []
    for item in items:
        if item.kind == HistoryItemKind.MESSAGE:
            if item.metadata.system_reminder:
                # Reminders reflect runtime state at injection time; keep the
                # stale operational noise out of compaction summaries.
                continue
            msg = item.content
            role = msg.role
            content = llm_message_text(msg, include_non_text_refs=True)
            if msg.tool_calls:
                if content:
                    lines.append(f"[{role}] {content}")
                for call in msg.tool_calls:
                    args = json.dumps(call.arguments, ensure_ascii=False, sort_keys=True)
                    lines.append(f"[{role} -> {call.name}] {args}")
            elif content:
                lines.append(f"[{role}] {content}")
        elif item.kind == HistoryItemKind.TOOL_RESULT:
            msg = tool_observation_to_llm_message(item.content)
            status = msg.metadata.get("status", "")
            tool_name = msg.metadata.get("tool_name", "")
            lines.append(f"[tool {tool_name}: {status}] {llm_message_text(msg)}")
        elif item.kind == HistoryItemKind.SUMMARY:
            lines.append(f"[summary] {str(item.content)}")
        elif item.kind == HistoryItemKind.ARTIFACT:
            lines.append(f"[artifact] {item.content.summary()}")
    return "\n".join(lines)


class AdaptiveHistoryBuilder(ContextBuilder):
    def __init__(
        self,
        token_budget: int,
        # 上下文窗口 token 上限。设为 0 则跳过 token 计数和 compact 触发。
        system_prompt: str = "",
        # 注入的 system 消息，如 ROLE_PROMPT。空字符串则不注入 system 消息。
        task_message: str = "",
        # 紧跟 system prompt 之后注入的 user 消息，用于显式任务指令（如 compact 节点）。
        tools: list[LLMToolSchema] | None = None,
        # Provider-neutral tool schemas are injected into ContextWindow.llm_tools.
        token_counter: TokenCounter | None = None,
        # Token 计数器，None 时不计数（estimated_tokens 为 0，不会触发 auto-compact）。
        compact_threshold: float = 0.8,
        # 触发 compact 的阈值比例。estimated_tokens 使用 context-only 计数，不含图片 payload；
        # 当 estimated_tokens > token_budget * compact_threshold 时，TruncationReport.overflow_tokens
        # > 0，route 函数据此路由到 compact 节点。
        prompt_profile: PromptProfile | None = None,
        # 分层 prompt profile。传入时优先使用 profile 渲染 prompt 层；
        # 未传入时保留 system_prompt/task_message 兼容路径。
        instruction_layers: tuple[PromptLayer, ...] = (),
        # 运行期解析出的 environment/project/user instruction layers。
    ):
        self.token_budget = token_budget
        self.system_prompt = system_prompt
        self.task_message = task_message
        self.tools = tools
        self.llm_tools = tools
        self.token_counter = token_counter
        self.compact_threshold = compact_threshold
        self.prompt_profile = prompt_profile
        self.instruction_layers = instruction_layers

    async def build(
        self,
        history: HistoryStore,
        *,
        node_id: str,
        run_id: str | None = None,
    ) -> ContextWindow:
        messages = self._prompt_messages()
        turn_prefix_messages: list[LLMMessage] = []

        latest = history.latest_summary()
        if latest and isinstance(latest.content, str):
            summary_message = LLMMessage(role="user", content=[TextBlock(SUMMARY_HEADER + latest.content)])
            messages.append(summary_message)
            turn_prefix_messages.append(summary_message)
            relevant_items = history.items_after(latest.id)
        else:
            relevant_items = history.items()

        if self._uses_flat_transcript():
            # Compact mode: dump history as flat text so the LLM reads it as data, not dialog
            text = _flatten_items(relevant_items)
            if text:
                messages.append(LLMMessage(role="user", content=[TextBlock(_fence_transcript(text))]))
        else:
            messages.extend(_project_items(relevant_items, prefix_messages=turn_prefix_messages))

        tokens = self._count(messages, self.llm_tools)
        truncated = 0
        if self.token_budget > 0:
            budget_at = int(self.token_budget * self.compact_threshold)
            truncated = max(tokens - budget_at, 0) if tokens > budget_at else 0

        return ContextWindow(
            llm_messages=messages,
            llm_tools=self.llm_tools,
            estimated_tokens=tokens,
            truncation_report=TruncationReport(
                original_tokens=tokens,
                final_tokens=tokens,
                overflow_tokens=truncated,
                strategy="adaptive",
            ),
        )

    def _count(self, messages: list[LLMMessage], tools: list[LLMToolSchema] | None = None) -> int:
        if self.token_counter is None:
            return 0
        return self.token_counter.count(messages, tools, include_image_payload=False)

    def _prompt_messages(self) -> list[LLMMessage]:
        if self.prompt_profile is not None:
            return PromptAssembler(self.prompt_profile).render_profile_messages(extra_layers=self.instruction_layers)

        messages: list[LLMMessage] = []
        if self.system_prompt:
            messages.append(LLMMessage(role="system", content=[TextBlock(self.system_prompt)]))
        if self.instruction_layers:
            messages.extend(
                PromptAssembler(PromptProfile(name="instructions")).render_profile_messages(
                    extra_layers=self.instruction_layers
                )
            )
        if self.task_message:
            messages.append(LLMMessage(role="user", content=[TextBlock(self.task_message)]))
        return messages

    def _uses_flat_transcript(self) -> bool:
        if self.task_message:
            return True
        return self.prompt_profile is not None and self.prompt_profile.name == "compact"
