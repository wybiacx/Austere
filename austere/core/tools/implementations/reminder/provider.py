from __future__ import annotations

import json
from typing import Any

from austere.core.tools.contracts.provider import RiskLevel, ToolCategory
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.implementations.reminder.registry import (
    MAX_MESSAGE_CHARS,
    ReminderRegistry,
    format_reminder_time,
)
from austere.core.tools.providers.local import LocalToolProvider

REMINDER_TOOL_NAMES = frozenset({"reminder_create", "reminder_list", "reminder_cancel"})


def _result_record(record: dict[str, Any]) -> dict[str, Any]:
    return {
        **record,
        "created_at": format_reminder_time(record["created_at"]),
        "next_due_at": format_reminder_time(record["next_due_at"]),
    }


def build_reminder_provider(registry: ReminderRegistry) -> LocalToolProvider:
    # Async wrappers keep the registry on the event loop; synchronous local tools run in threads.
    async def create(message: str, delay_seconds: int, max_notifications: int = 1) -> ToolResult:
        try:
            record = _result_record(registry.create(message, delay_seconds, max_notifications))
        except (ValueError, OverflowError) as exc:
            return ToolResult(status="error", text=str(exc))
        return ToolResult(
            status="ok",
            text=(
                "Reminder created. Active only in this session; exit/load/rollback invalidates it. "
                "Stopping the current reply does not cancel it. You will be notified when due; do not poll.\n"
                + json.dumps(record, ensure_ascii=False)
            ),
            data=record,
        )

    async def list_reminders() -> ToolResult:
        records = [_result_record(record) for record in registry.list_active()]
        return ToolResult(status="ok", text=json.dumps(records, ensure_ascii=False), data=records)

    async def cancel(reminder_id: str) -> ToolResult:
        try:
            record = _result_record(registry.cancel(reminder_id))
        except ValueError as exc:
            return ToolResult(status="error", text=str(exc))
        return ToolResult(status="ok", text=json.dumps(record, ensure_ascii=False), data=record)

    provider = LocalToolProvider(provider_name="first_party")
    provider.register(
        name="reminder_create",
        description=(
            "Create a session-only reminder. The first notification is due after delay_seconds. "
            "max_notifications defaults to 1 (one-shot); set it explicitly above 1 for finite repetition. "
            "Each further interval starts after the previous notice is delivered. Busy sessions do not "
            "accumulate notices. Returned created_at and next_due_at use ISO 8601 with the local UTC offset. "
            "Due notices wake the idle agent, without authorizing any subsequent action."
        ),
        parameters={
            "type": "object",
            "properties": {
                "message": {"type": "string", "minLength": 1, "maxLength": MAX_MESSAGE_CHARS},
                "delay_seconds": {"type": "integer", "minimum": 1},
                "max_notifications": {"type": "integer", "minimum": 1, "default": 1},
            },
            "required": ["message", "delay_seconds"],
            "additionalProperties": False,
        },
        func=create,
        risk=RiskLevel.SAFE,
        category=ToolCategory.BUILTIN,
    )
    provider.register(
        name="reminder_list",
        description=(
            "List active reminders with pending state, next estimated time and notification counts. "
            "Listing never consumes a notice. Do not poll for timeouts; notifications arrive automatically."
        ),
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        func=list_reminders,
        risk=RiskLevel.SAFE,
        category=ToolCategory.BUILTIN,
    )
    provider.register(
        name="reminder_cancel",
        description="Cancel a reminder by ID, including an undelivered notice. Already-ended reminders stay ended.",
        parameters={
            "type": "object",
            "properties": {"reminder_id": {"type": "string"}},
            "required": ["reminder_id"],
            "additionalProperties": False,
        },
        func=cancel,
        risk=RiskLevel.SAFE,
        category=ToolCategory.BUILTIN,
    )
    return provider
