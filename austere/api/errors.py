from __future__ import annotations


class AustereAPIError(Exception):
    """Base exception for the public Austere SDK."""


class AustereConfigurationError(AustereAPIError):
    """Raised when SDK configuration cannot produce a runnable runtime."""


class AustereExecutionError(AustereAPIError):
    """Raised when a started SDK run fails during execution."""

    def __init__(self, message: str, *, run_id: str | None = None):
        super().__init__(message)
        self.run_id = run_id
