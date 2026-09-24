from __future__ import annotations


class LLMStreamInterrupted(RuntimeError):
    """Raised when a provider closes a streaming response before completion."""


class LLMProviderStreamError(RuntimeError):
    """In-band provider failure arriving on an already-established stream.

    The HTTP layer said 200 and the SSE stream carried an error payload, so
    status-code classification never applies. Providers normalize SDK-raised
    in-band errors into this shape (with the provider's structured
    ``error_type``/``error_code`` fields when available) so the retry layer
    can classify without importing provider SDKs.
    """

    def __init__(self, message: str, *, error_type: str = "", error_code: str = ""):
        self.message = message
        self.error_type = error_type
        self.error_code = error_code
        detail = f"{error_type}: {message}" if error_type else message
        super().__init__(detail or "provider stream error")


class LLMCapabilityError(RuntimeError):
    """Raised when a request requires a model capability the provider does not support."""
