"""Minimal LocalToolProvider registering a single `echo` tool."""

from __future__ import annotations

from austere.core.tools.providers.local import LocalToolProvider


def _provider() -> LocalToolProvider:
    provider = LocalToolProvider()
    provider.register(
        "echo",
        "Echo text.",
        {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
        lambda text: text,
    )
    return provider
