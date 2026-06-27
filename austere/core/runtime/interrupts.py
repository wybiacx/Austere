from __future__ import annotations

from enum import StrEnum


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
