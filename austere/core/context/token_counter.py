from __future__ import annotations

import json
from typing import Any, Protocol


class TokenCounter(Protocol):
    def count(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> int: ...


class TiktokenCounter:
    def __init__(self, model: str = "cl100k_base"):
        import tiktoken

        self._encoder = tiktoken.get_encoding(model)

    def count(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> int:
        total = 0
        for message in messages:
            for key in ("content", "reasoning", "reasoning_content"):
                value = message.get(key)
                if isinstance(value, str):
                    total += len(self._encoder.encode(value))
            tool_calls = message.get("tool_calls")
            if isinstance(tool_calls, list):
                for tc in tool_calls:
                    fn = tc.get("function", {})
                    for field in ("name", "arguments"):
                        value = fn.get(field)
                        if isinstance(value, str):
                            total += len(self._encoder.encode(value))
        if tools:
            serialized_tools = json.dumps(tools, ensure_ascii=False, sort_keys=True)
            total += len(self._encoder.encode(serialized_tools))
        return total
