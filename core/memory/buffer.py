from typing import Any

import tiktoken

from core.logger import get_logger

_logger = get_logger("memory")


class MemoryBuffer:
    def __init__(self, system_prompt: str, max_tokens: int = 1_000_000):
        self.system_prompt = system_prompt
        self.max_tokens = max_tokens
        self._encoder = tiktoken.get_encoding("cl100k_base")
        self.current_tokens = 0
        self.messages: list[dict] = [{"role": "system", "content": system_prompt}]

    def add_assistant_message(self, message: dict[str, Any]) -> None:
        # assistant message may contain reasoning/reasoning_content/reasoning_detail need feed back to api
        # when LLM call tools in reasoning stage
        self.messages.append(message)

    def add_user_message(self, content: str) -> None:
        self.messages.append({"role": "user", "content": content})

    def add_tool_result(self, tool_call_id: str, content: str) -> None:
        self.messages.append({"role": "tool", "tool_call_id": tool_call_id, "content": content})

    def get_context(self) -> list[dict[str, Any]]:
        return self.messages

    def update_usage(self, usage: dict[str, Any]) -> None:
        total_tokens = usage.get("total_tokens") if usage else None
        if total_tokens is None:
            return
        self.current_tokens = total_tokens
        self._prune()

    def get_usage_percent(self) -> float:
        if self.max_tokens <= 0:
            return 100.0
        return 100 * self.current_tokens / self.max_tokens

    def _count_tokens(self, text: str) -> int:
        return len(self._encoder.encode(text))

    def _message_token_count(self, msg: dict[str, Any]) -> int:
        """Estimate token count of a message, covering content, reasoning fields,
        and tool_calls."""
        total = 0
        for field in ("content", "reasoning", "reasoning_content"):
            value = msg.get(field)
            if isinstance(value, str):
                total += self._count_tokens(value)
            elif isinstance(value, list):
                for part in value:
                    if isinstance(part, dict):
                        total += self._count_tokens(part.get("text", ""))
        for tc in msg.get("tool_calls", []) or []:
            tc_json = f"{tc.get('id', '')}{tc.get('function', {}).get('name', '')}{tc.get('function', {}).get('arguments', '')}"
            total += self._count_tokens(tc_json)
        return total

    def _prune(self) -> None:
        """Drop oldest non-system messages when approaching the token limit.

        Drops messages from the front (after the system prompt) until under
        80% of max_tokens. Uses tiktoken to estimate token counts.
        """
        if self.current_tokens <= self.max_tokens * 0.9:
            return
        pre_pct = self.get_usage_percent()
        pre_msg_count = len(self.messages)
        drop_count = 0
        for i in range(1, len(self.messages)):
            if self.current_tokens <= self.max_tokens * 0.6:
                break
            self.current_tokens -= self._message_token_count(self.messages[i])
            drop_count += 1
        if drop_count > 0:
            self.messages = [self.messages[0]] + self.messages[1 + drop_count :]
            _logger.info(
                "pruned %d messages (%d → %d), tokens %.0f%% → %.0f%%",
                drop_count,
                pre_msg_count,
                len(self.messages),
                pre_pct,
                self.get_usage_percent(),
            )
