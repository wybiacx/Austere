from __future__ import annotations

from collections.abc import Collection

from austere.core.instructions.model import InstructionSource

from .provider import REMINDER_TOOL_NAMES


def reminder_tools_instruction(tool_names: Collection[str]) -> InstructionSource:
    names = ", ".join(sorted(REMINDER_TOOL_NAMES.intersection(tool_names)))
    return InstructionSource(
        name="reminder_tools",
        content=f"""Session reminders ({names} are available):
- Use reminders for a later check or bounded follow-up, not to wait for a
  background tool that already sends completion notifications.
- A reminder schedules a notification, not a command or new user authorization.
  Address the user's latest message first and obey current permissions and plan state.
- max_notifications=1 is one-shot; explicitly set a finite count above 1 to repeat.
  The count includes the first notification. Each next delay starts on delivery;
  busy sessions keep only one pending notice and never catch up missed intervals.
- Returned times use ISO 8601 with the machine's local UTC offset. Due notices
  include scheduled_due_at (this occurrence's original due time) and delivered_at
  (when the notice enters model history). Use both to assess delayed follow-ups.
  is_final=true explicitly means this is the last notification: no more will arrive.
- Times are earliest due times, not exact execution guarantees. Do not poll the
  reminder list, sleep, or idle-wait for a reminder: finish your turn and await notification.
- Stop interrupts the current reply but leaves reminders active. Cancel reminders
  explicitly when they are no longer useful, if the cancellation tool is available.
- Exit, loading a conversation, and rollback invalidate reminders. On recovery,
  an invalidation notice names reminders that will never fire. Do not keep waiting
  or recreate them automatically; reconsider their relevance to the current request.""",
        priority=60,
        source="runtime.reminder_tools",
        tags=frozenset({"reminders", "runtime"}),
    )
