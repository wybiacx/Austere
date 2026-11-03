"""Time-context runtime reminder: the current local time at each injection.

The system prompt carries no date (it would break the prompt cache every
turn), so the runtime appends the current local time as a regenerable
reminder behind each user message, wake opening, steer, and summary.
"""

from __future__ import annotations

from datetime import datetime

TIME_CONTEXT_REMINDER_NAME = "time_context"

# Fixed English names: ``%A`` follows the process LC_TIME locale.
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def local_now() -> datetime:
    """Current wall-clock time with the local UTC offset (DST-aware)."""
    return datetime.now().astimezone()


def render_time_context(now: datetime) -> str:
    """``Current local time: 2026-11-02T14:03+08:00 (Monday)``.

    ``now`` must be timezone-aware so the offset is explicit.
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("render_time_context requires a timezone-aware datetime")
    return f"Current local time: {now.isoformat(timespec='minutes')} ({_WEEKDAYS[now.weekday()]})"
