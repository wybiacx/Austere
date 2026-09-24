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


def is_context_capacity_error(exc: BaseException) -> bool:
    """Recognize explicit capacity failures, never generic 400s or throttling."""
    seen: set[int] = set()
    while id(exc) not in seen:
        seen.add(id(exc))
        fields = [getattr(exc, name, None) for name in ("code", "error_code", "error_type")]
        body = getattr(exc, "body", None)
        if isinstance(body, dict):
            error = body.get("error", body)
            if isinstance(error, dict):
                fields.extend((error.get("code"), error.get("type")))
        if any(
            value in ("context_length_exceeded", "context_window_exceeded", "input_tokens_exceeded") for value in fields
        ):
            return True
        if isinstance(exc, LLMProviderStreamError) or getattr(exc, "status_code", None) in (400, 413, 422):
            message = str(exc).lower()
            if any(
                phrase in message
                for phrase in (
                    "maximum context length",
                    "prompt is too long",
                    "prompt too long",
                    "input is too long",
                    "exceeds the context window",
                    "exceeds context window",
                )
            ):
                return True
        cause = exc.__cause__
        if cause is None:
            break
        exc = cause
    return False


class LLMCapabilityError(RuntimeError):
    """Raised when a request requires a model capability the provider does not support."""
