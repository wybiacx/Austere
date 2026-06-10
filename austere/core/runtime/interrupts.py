from __future__ import annotations

from enum import StrEnum


class InterruptStateKey(StrEnum):
    USER_STOP_REQUESTED = "user_stop_requested"
    CANCEL_REASON = "cancel_reason"


class InterruptReason(StrEnum):
    USER_STOP = "user requested to stop the current turn"
    STREAM_INTERRUPTED = "model stream closed before completion"


class InterruptMessage(StrEnum):
    USER_STOP = "[Assistant response stopped by user before completion.]"
    STREAM_INTERRUPTED = "[Assistant response interrupted because the model stream closed before completion.]"
