from __future__ import annotations

import re
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class RequestRejection:
    status_code: int = 0
    parameter: str = ""
    partial: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


class LLMRequestRejected(RuntimeError):
    """Safe terminal request error; never retain a provider response in its message."""

    def __init__(self, rejection: RequestRejection):
        self.request_rejection = rejection
        detail = f" ({rejection.parameter})" if rejection.parameter else ""
        super().__init__(f"model request parameters were rejected{detail}")


class LLMStreamInterrupted(RuntimeError):
    """Raised when a provider closes a streaming response before completion."""

    def __init__(self, message: str = "", *, request_rejection: RequestRejection | None = None):
        super().__init__(message)
        self.request_rejection = request_rejection


def request_rejection(exc: BaseException) -> RequestRejection | None:
    value = getattr(exc, "request_rejection", None)
    return value if isinstance(value, RequestRejection) else None


def classify_request_rejection(exc: Exception, *, status_code: int | None, partial: bool) -> RequestRejection | None:
    """Extract only allowlisted identifiers; response text is never returned."""
    in_band = isinstance(exc, LLMProviderStreamError) and (
        exc.error_type == "invalid_request_error" or exc.error_code == "invalid_request_error"
    )
    if status_code not in {400, 422} and not in_band:
        return None
    parameter = ""
    param = getattr(exc, "param", None)
    identifiers = (
        "reasoning_effort",
        "extra_body.reasoning.effort",
        "reasoning.effort",
        "output_config.effort",
        "thinking",
        "effort",
    )
    body = getattr(exc, "body", None)
    error = body.get("error", body) if isinstance(body, dict) else {}
    if not param and isinstance(error, dict):
        param = error.get("param")
    message = error.get("message", "") if isinstance(error, dict) else ""
    if not message:
        message = getattr(exc, "message", "")
    # A structured non-reasoning parameter takes precedence over incidental prose.
    evidence = param if isinstance(param, str) and param else message
    if isinstance(evidence, str):
        for identifier in identifiers:
            if re.search(r"(?<![\w.])" + re.escape(identifier) + r"(?![\w.])", evidence):
                parameter = identifier
                break
    return RequestRejection(
        status_code=status_code if status_code in {400, 422} else 0, parameter=parameter, partial=partial
    )


class LLMProviderStreamError(RuntimeError):
    """In-band provider failure arriving on an already-established stream.

    The HTTP layer said 200 and the SSE stream carried an error payload, so
    status-code classification never applies. Providers normalize SDK-raised
    in-band errors into this shape (with the provider's structured
    ``error_type``/``error_code``/``param`` fields when available) so the retry
    layer can classify without importing provider SDKs or guessing from prose.
    """

    def __init__(self, message: str, *, error_type: str = "", error_code: str = "", param: str = ""):
        self.message = message
        self.error_type = error_type
        self.error_code = error_code
        self.param = param
        detail = f"{error_type}: {message}" if error_type else message
        super().__init__(detail or "provider stream error")


class LLMCapabilityError(RuntimeError):
    """Raised when a request requires a model capability the provider does not support."""
