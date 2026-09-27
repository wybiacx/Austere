"""Session reminder tool blocks and shared record presentation."""

from __future__ import annotations

import json
from typing import Any

from rich.console import Group, RenderableType
from rich.text import Text

from austere.tui import messages
from austere.tui.blocks import ClampedRenderable, block, result_block
from austere.tui.layout import LABEL_SEP, compact, count_phrase, format_duration, omitted_more_note
from austere.tui.tools.base import ToolRenderContext, ToolRenderer, is_error_result, tool_head
from austere.tui.tools.registry import register

_LIST_LIMIT = 5
_STATUS_KEYS = {
    "active": "tools.reminder.active",
    "canceled": "tools.reminder.canceled",
    "completed": "tools.reminder.completed",
    "invalidated": "tools.reminder.invalidated",
}


def _parse_result(ctx: ToolRenderContext) -> Any:
    text = ctx.result_text.strip()
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        # Create historically prefixes its JSON with one model-facing prose line.
        if ctx.name == "reminder_create" and "\n" in text:
            try:
                return json.loads(text.partition("\n")[2])
            except (ValueError, TypeError):
                pass
    return None


def _valid_record(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    if not all(isinstance(value.get(key), str) and value[key] for key in ("id", "message", "status")):
        return False
    if value["status"] not in _STATUS_KEYS:
        return False
    for key, minimum in (("delay_seconds", 1), ("max_notifications", 1), ("notifications_delivered", 0)):
        if type(value.get(key)) is not int or value[key] < minimum:
            return False
    if value["notifications_delivered"] > value["max_notifications"]:
        return False
    if "pending" in value and type(value["pending"]) is not bool:
        return False
    return "next_due_at" in value and (value["next_due_at"] is None or isinstance(value["next_due_at"], str))


def _counts(record: dict[str, Any]) -> str:
    return messages.text(
        "tools.reminder.counts", delivered=record["notifications_delivered"], limit=record["max_notifications"]
    )


def _record_body(record: dict[str, Any], *, max_lines: int, session_note: bool = False) -> RenderableType:
    parts = [
        messages.text("tools.reminder.interval", interval=format_duration(record["delay_seconds"] * 1000)),
        _counts(record),
    ]
    if session_note:
        parts.append(messages.text("tools.reminder.session_only"))
    details: list[RenderableType] = [Text(LABEL_SEP.join(parts), style="muted")]
    if record["next_due_at"]:
        details.append(Text(messages.text("tools.reminder.next_due", time=record["next_due_at"]), style="muted"))
    details.append(ClampedRenderable(Text(record["message"], style="body"), max_lines=max_lines))
    return Group(*details)


def render_reminder_notice(row: dict[str, Any], *, delivered: int, limit: int, invalidated: bool) -> RenderableType:
    head = Text(messages.text("tools.reminder.notice_title", id=str(row.get("id", ""))), style="label.tool")
    head.append(LABEL_SEP + messages.text("tools.reminder.counts", delivered=delivered, limit=limit), style="muted")
    details: list[RenderableType] = []
    if invalidated:
        head.append(LABEL_SEP + messages.text("tools.reminder.invalidated"), style="warning")
        reason_key = {
            "restart": "tools.reminder.reason_restart",
            "rollback": "tools.reminder.reason_rollback",
        }.get(str(row.get("reason", "")), "tools.reminder.no_further")
        details.append(Text(messages.text(reason_key), style="muted"))
    else:
        # Old recordings have counts but no explicit final flag; never infer from default counts.
        final = row.get("is_final") is True or (
            "is_final" not in row
            and "notifications_delivered" in row
            and "max_notifications" in row
            and delivered >= limit
        )
        if final:
            head.append(LABEL_SEP + messages.text("tools.reminder.final"), style="success")
        delivered_at = row.get("delivered_at")
        if isinstance(delivered_at, str) and delivered_at:
            details.append(Text(messages.text("tools.reminder.delivered_at", time=delivered_at), style="muted"))
    details.append(Text(row["message"], style="body"))
    return block(head, Group(*details))


class _ReminderRenderer(ToolRenderer):
    result_supersedes_call = True

    def render_call(self, ctx: ToolRenderContext) -> RenderableType:
        args = ctx.arguments_for_display
        target = args.get("reminder_id") or args.get("message") or ""
        return tool_head(ctx.name, compact(str(target)))

    def result_bullet_style(self, ctx: ToolRenderContext) -> str:
        return "danger" if is_error_result(ctx) else "success"

    def render_result(self, ctx: ToolRenderContext) -> RenderableType | None:
        if is_error_result(ctx):
            return result_block(
                ctx.name,
                ctx.status if ctx.status != "ok" else "error",
                ctx.result_text,
                extra=str(ctx.arguments_for_display.get("reminder_id", "")),
                kind="error",
                branch=True,
            )
        value = _parse_result(ctx)
        if self.name == "reminder_list":
            if not isinstance(value, list) or not all(_valid_record(row) for row in value):
                return self._fallback_result(ctx)
            return self._render_list(ctx, value)
        if not _valid_record(value):
            return self._fallback_result(ctx)
        state = messages.text(_STATUS_KEYS[value["status"]])
        if self.name == "reminder_create" and value["status"] == "active":
            state = messages.text("tools.reminder.created")
        return block(
            tool_head(ctx.name, LABEL_SEP.join((value["id"], state))),
            _record_body(value, max_lines=3, session_note=self.name == "reminder_create"),
        )

    def _fallback_result(self, ctx: ToolRenderContext) -> RenderableType:
        return super().render_result(ctx) or tool_head(ctx.name, messages.text("tools.reminder.unavailable"))

    def _render_list(self, ctx: ToolRenderContext, records: list[dict[str, Any]]) -> RenderableType:
        head = tool_head(ctx.name, count_phrase(len(records), "reminder"))
        if not records:
            return block(head, Text(messages.text("tools.reminder.empty"), style="muted"))
        rows: list[RenderableType] = []
        for record in records[:_LIST_LIMIT]:
            state = messages.text("tools.reminder.pending" if record.get("pending") else _STATUS_KEYS[record["status"]])
            row_head = Text(record["id"], style="label.tool")
            row_head.append(LABEL_SEP + state, style="muted")
            rows.append(block(row_head, _record_body(record, max_lines=2)))
        if len(records) > _LIST_LIMIT:
            rows.append(Text(omitted_more_note(len(records) - _LIST_LIMIT, noun="reminder"), style="muted"))
        return block(head, Group(*rows), form="rule_flush")


class ReminderCreateRenderer(_ReminderRenderer):
    name = "reminder_create"


class ReminderListRenderer(_ReminderRenderer):
    name = "reminder_list"


class ReminderCancelRenderer(_ReminderRenderer):
    name = "reminder_cancel"


register(ReminderCreateRenderer())
register(ReminderListRenderer())
register(ReminderCancelRenderer())
