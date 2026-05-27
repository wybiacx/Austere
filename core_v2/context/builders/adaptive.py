from __future__ import annotations

from typing import Any

from core_v2.context.builders.base import ContextBuilder
from core_v2.context.memory_store import ItemKind, MemoryStore
from core_v2.context.token_counter import TokenCounter
from core_v2.context.window import ContextWindow, TruncationReport

SUMMARY_HEADER = (
    "[CONVERSATION HISTORY SUMMARY]\n"
    "Below is a summary of the previous conversation. Continue based on this context:\n"
)

COMPACT_SYSTEM_PROMPT = """\
## ROLE
You are a Conversation Compactor. Your ONLY job is to produce a structured summary of the conversation below.

## CRITICAL
- You are NOT continuing the conversation. You are COMPRESSING it.
- Do NOT generate a reply, answer, or story.
- Output ONLY the <summary> XML block, nothing else.

## OUTPUT FORMAT
<summary>
  <user_intent>What the user asked for, with details and constraints preserved</user_intent>
  <actions>
    <action><tool>name</tool><purpose>why</purpose><result>key outcome</result></action>
  </actions>
  <current_state>Done, in progress, pending</current_state>
  <decisions>Choices made and why</decisions>
  <open_questions>Unresolved items</open_questions>
</summary>

## RULES
- Include actual values, counts, paths, and error messages — be specific.
- Omit redundant retries, trivial back-and-forth.
- Output ONLY the <summary> tag — keep under 2000 tokens."""

COMPACT_TASK_MESSAGE = """\
The conversation below is too long for the context window. Summarize it into a <summary> block following your system prompt.

DO NOT continue the conversation. DO NOT reply to the user. Just output the <summary>."""


def _project_items(items) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    for item in items:
        if item.kind == ItemKind.MESSAGE:
            messages.append(item.content)
        elif item.kind == ItemKind.TOOL_RESULT:
            messages.append(item.content.to_message())
    return messages


def _flatten_items(items) -> str:
    """Convert memory items into a flat text transcript for compaction."""
    lines: list[str] = []
    for item in items:
        if item.kind == ItemKind.MESSAGE:
            msg = item.content
            role = msg.get("role", "?")
            content = str(msg.get("content") or "")
            tool_calls = msg.get("tool_calls")
            if tool_calls:
                if content:
                    lines.append(f"[{role}] {content}")
                for tc in tool_calls:
                    fn = tc.get("function", {})
                    name = fn.get("name", "")
                    args = fn.get("arguments", "")
                    lines.append(f"[{role} -> {name}] {args}")
            elif content:
                lines.append(f"[{role}] {content}")
        elif item.kind == ItemKind.TOOL_RESULT:
            obs = item.content
            lines.append(
                f"[tool {obs.tool_name}: {obs.result.status}] {obs.result.text}"
            )
        elif item.kind == ItemKind.SUMMARY:
            lines.append(f"[summary] {str(item.content)}")
        elif item.kind == ItemKind.ARTIFACT:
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
        tools: list[dict[str, Any]] | None = None,
        # OpenAI function-calling 格式的工具 schema 列表，注入到 ContextWindow.tools。
        token_counter: TokenCounter | None = None,
        # Token 计数器，None 时不计数（estimated_tokens 为 0，不会触发 auto-compact）。
        compact_threshold: float = 0.8,
        # 触发 compact 的阈值比例。当 estimated_tokens > token_budget * compact_threshold 时，
        # TruncationReport.overflow_tokens > 0，route 函数据此路由到 compact 节点。
    ):
        self.token_budget = token_budget
        self.system_prompt = system_prompt
        self.task_message = task_message
        self.tools = tools
        self.token_counter = token_counter
        self.compact_threshold = compact_threshold

    async def build(
        self,
        store: MemoryStore,
        *,
        node_id: str,
        run_id: str | None = None,
    ) -> ContextWindow:
        messages: list[dict[str, Any]] = []

        if self.system_prompt:
            messages.append({"role": "system", "content": self.system_prompt})
        if self.task_message:
            messages.append({"role": "user", "content": self.task_message})

        latest = store.latest_summary()
        if latest and isinstance(latest.content, str):
            messages.append({"role": "user", "content": SUMMARY_HEADER + latest.content})
            relevant_items = store.items_after(latest.id)
        else:
            relevant_items = store.items()

        if self.task_message:
            # Compact mode: dump history as flat text so the LLM reads it as data, not dialog
            text = _flatten_items(relevant_items)
            if text:
                messages.append({"role": "user", "content": text})
        else:
            messages.extend(_project_items(relevant_items))

        tokens = self._count(messages, self.tools)
        truncated = 0
        if self.token_budget > 0:
            budget_at = int(self.token_budget * self.compact_threshold)
            truncated = max(tokens - budget_at, 0) if tokens > budget_at else 0

        return ContextWindow(
            messages=messages,
            tools=self.tools,
            estimated_tokens=tokens,
            truncation_report=TruncationReport(
                original_tokens=tokens,
                final_tokens=tokens,
                overflow_tokens=truncated,
                strategy="adaptive",
            ),
        )

    def _count(self, messages: list[dict], tools: list[dict[str, Any]] | None = None) -> int:
        if self.token_counter is None:
            return 0
        return self.token_counter.count(messages, tools)
