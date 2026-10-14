from __future__ import annotations

from enum import StrEnum
from typing import Any


class InterruptStateKey(StrEnum):
    USER_STOP_REQUESTED = "user_stop_requested"
    CANCEL_REASON = "cancel_reason"


# Interrupt keys that live only in-process for the duration of a turn and must
# never be persisted into a checkpoint. Nodes consult USER_STOP_REQUESTED only
# inside their own CancelledError handler, so it is meaningless in a restored
# snapshot; persisting it would let a resumed run act on a stop it never saw.
# CANCEL_REASON is intentionally excluded here — it is persisted so the next
# begin_turn() can explain unmatched pending tool calls.
TRANSIENT_STATE_KEYS: frozenset[str] = frozenset({InterruptStateKey.USER_STOP_REQUESTED.value})


class InterruptReason(StrEnum):
    USER_STOP = "user requested to stop the current turn"
    STREAM_INTERRUPTED = "model stream closed before completion"


class InterruptMessage(StrEnum):
    USER_STOP = "[Assistant response stopped by user before completion.]"
    STREAM_INTERRUPTED = "[Assistant response interrupted because the model stream closed before completion.]"


def request_user_stop(state: Any, reason: str) -> None:
    """Flag an in-process user stop and record why, before canceling the turn task."""
    state.data[InterruptStateKey.USER_STOP_REQUESTED.value] = True
    state.data[InterruptStateKey.CANCEL_REASON.value] = reason


def is_user_stop_requested(state: Any) -> bool:
    return bool(state.data.get(InterruptStateKey.USER_STOP_REQUESTED.value))


def clear_user_stop(state: Any) -> None:
    state.data.pop(InterruptStateKey.USER_STOP_REQUESTED.value, None)


def record_cancel_reason(state: Any, reason: str, *, overwrite: bool = True) -> None:
    """Persist why the run stopped abnormally; overwrite=False keeps an earlier reason."""
    if overwrite:
        state.data[InterruptStateKey.CANCEL_REASON.value] = reason
    else:
        state.data.setdefault(InterruptStateKey.CANCEL_REASON.value, reason)


def take_cancel_reason(state: Any) -> str | None:
    return state.data.pop(InterruptStateKey.CANCEL_REASON.value, None)
