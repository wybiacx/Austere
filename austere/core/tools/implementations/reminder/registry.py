from __future__ import annotations

import asyncio
import contextvars
import copy
import time
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

REMINDER_STATE_KEY = "reminders"
MAX_ACTIVE_REMINDERS = 50
MAX_MESSAGE_CHARS = 2000


def format_reminder_time(timestamp: float | None) -> str | None:
    if timestamp is None:
        return None
    return datetime.fromtimestamp(timestamp, tz=UTC).astimezone().isoformat(timespec="seconds")


def reminder_records(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return data.get(REMINDER_STATE_KEY, {}).get("items", {})


def invalidate_reminders(data: dict[str, Any], *, reason: str) -> None:
    """Persist explanations, never reconstruct timers from a restored snapshot."""
    for record in reminder_records(data).values():
        if record["status"] == "active":
            record["status"] = "invalidated"
            record["next_due_at"] = None
            record["invalidation_pending"] = reason


def pending_invalidations(data: dict[str, Any]) -> tuple[dict[str, Any], ...]:
    return tuple(
        copy.deepcopy(record) for record in reminder_records(data).values() if record.get("invalidation_pending")
    )


def mark_invalidations_notified(data: dict[str, Any], ids: Sequence[str]) -> None:
    records = reminder_records(data)
    for reminder_id in ids:
        if reminder_id in records:
            records[reminder_id].pop("invalidation_pending", None)


class ReminderRegistry:
    """Timers are runtime-local; only audit records belong to RunState.data.

    All mutations run synchronously on the event loop. One pending notice per
    reminder bounds busy-session backlog; delivery arms the next interval.
    """

    def __init__(
        self,
        state_provider: Callable[[], dict[str, Any]],
        *,
        clock: Callable[[], float] = time.time,
        call_later: Callable[..., asyncio.TimerHandle] | None = None,
    ) -> None:
        self._state_provider = state_provider
        self._clock = clock
        self._call_later = call_later
        self._handles: dict[str, asyncio.TimerHandle] = {}
        self._pending: dict[str, None] = {}
        self._listener: Callable[[], None] | None = None
        self._closed = False

    def set_listener(self, listener: Callable[[], None]) -> None:
        self._listener = listener

    def create(self, message: str, delay_seconds: int, max_notifications: int = 1) -> dict[str, Any]:
        if self._closed:
            raise ValueError("Reminder registry is closed.")
        if not isinstance(message, str) or not message.strip() or len(message) > MAX_MESSAGE_CHARS:
            raise ValueError(f"message must be non-empty and at most {MAX_MESSAGE_CHARS} characters.")
        for name, value in (("delay_seconds", delay_seconds), ("max_notifications", max_notifications)):
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer.")
        if len(self.list_active()) >= MAX_ACTIVE_REMINDERS:
            raise ValueError(f"At most {MAX_ACTIVE_REMINDERS} active reminders are allowed.")
        now = self._clock()
        try:
            next_due_at = now + delay_seconds
            format_reminder_time(now)
            format_reminder_time(next_due_at)
        except (OverflowError, OSError, ValueError):
            raise ValueError("Reminder times must fit the ISO 8601 datetime range.") from None
        record = {
            "id": uuid.uuid4().hex,
            "message": message,
            "delay_seconds": delay_seconds,
            "max_notifications": max_notifications,
            "notifications_delivered": 0,
            "status": "active",
            "created_at": now,
            "next_due_at": next_due_at,
        }
        self._arm(record)
        container = self._state_provider().setdefault(REMINDER_STATE_KEY, {"items": {}})
        container["items"][record["id"]] = record
        return copy.deepcopy(record)

    def _arm(self, record: dict[str, Any]) -> None:
        reminder_id = record["id"]
        schedule = self._call_later or asyncio.get_running_loop().call_later

        def due() -> None:
            # A canceled callback (or an older interval) must never resurrect a notice.
            if self._closed or self._handles.get(reminder_id) is not handle:
                return
            self._handles.pop(reminder_id)
            self._pending[reminder_id] = None
            if self._listener is not None:
                self._listener()

        handle = schedule(record["delay_seconds"], due, context=contextvars.Context())
        self._handles[reminder_id] = handle

    def list_active(self) -> list[dict[str, Any]]:
        rows = []
        for record in reminder_records(self._state_provider()).values():
            if record["status"] == "active":
                row = copy.deepcopy(record)
                row["pending"] = record["id"] in self._pending
                row["remaining_notifications"] = record["max_notifications"] - record["notifications_delivered"]
                rows.append(row)
        return rows

    def peek_due(self) -> tuple[dict[str, Any], ...]:
        records = reminder_records(self._state_provider())
        return tuple(copy.deepcopy(records[reminder_id]) for reminder_id in self._pending)

    def mark_notified(self, ids: Sequence[str]) -> None:
        records = reminder_records(self._state_provider())
        for reminder_id in ids:
            if reminder_id not in self._pending:
                continue
            self._pending.pop(reminder_id)
            record = records[reminder_id]
            record["notifications_delivered"] += 1
            if record["notifications_delivered"] >= record["max_notifications"]:
                record["status"] = "completed"
                record["next_due_at"] = None
            else:
                record["next_due_at"] = self._clock() + record["delay_seconds"]
                self._arm(record)

    def cancel(self, reminder_id: str) -> dict[str, Any]:
        if not isinstance(reminder_id, str):
            raise ValueError("reminder_id must be a string.")
        record = reminder_records(self._state_provider()).get(reminder_id)
        if record is None:
            raise ValueError(f"Unknown reminder '{reminder_id}'.")
        handle = self._handles.pop(reminder_id, None)
        if handle is not None:
            handle.cancel()
        self._pending.pop(reminder_id, None)
        if record["status"] == "active":
            record["status"] = "canceled"
            record["next_due_at"] = None
        return copy.deepcopy(record)

    def reset(self) -> None:
        for handle in self._handles.values():
            handle.cancel()
        self._handles.clear()
        self._pending.clear()

    def close(self) -> None:
        self.reset()
        self._listener = None
        self._closed = True
