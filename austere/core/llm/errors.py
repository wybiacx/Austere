from __future__ import annotations


class LLMStreamInterrupted(RuntimeError):
    """Raised when a provider closes a streaming response before completion."""
