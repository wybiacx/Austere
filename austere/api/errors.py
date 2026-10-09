from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from austere.api.types import TurnResult


class AustereAPIError(Exception):
    """Base exception for the public Austere SDK."""


class AustereConfigurationError(AustereAPIError):
    """Configuration cannot produce a runnable client."""


class AustereStateError(AustereAPIError):
    """The requested operation is not valid in the client's current state."""


class AustereRunNotFoundError(AustereAPIError):
    """The requested saved run does not exist."""


class AusterePersistenceError(AustereAPIError):
    """An explicit save, load, or rollback recovery operation failed."""


class AustereExecutionError(AustereAPIError):
    """Execution failed; partial_result contains the work collected so far."""

    def __init__(
        self,
        message: str,
        *,
        run_id: str | None = None,
        turn_id: str = "",
        code: str = "execution_error",
        partial_result: TurnResult | None = None,
    ):
        super().__init__(message)
        self.run_id = run_id
        self.turn_id = turn_id
        self.code = code
        self.partial_result = partial_result
