from __future__ import annotations

from typing import Any


def is_legal_chat_message(message: dict[str, Any]) -> bool:
    """Return whether a message is safe to send to OpenAI-shaped chat APIs."""
    if message.get("role") != "assistant":
        return True
    return _has_content(message.get("content")) or bool(message.get("tool_calls"))


def _has_content(content: Any) -> bool:
    if content is None:
        return False
    if isinstance(content, str):
        return content != ""
    if isinstance(content, list):
        return bool(content)
    return True
