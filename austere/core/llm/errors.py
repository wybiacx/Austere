from __future__ import annotations


class LLMStreamInterrupted(RuntimeError):
    """Raised when a provider closes a streaming response before completion."""


class LLMCapabilityError(RuntimeError):
    """Raised when a request requires a model capability the provider does not support."""
