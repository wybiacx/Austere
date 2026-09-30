"""Scrollable current-turn and task-list renderables, never fixed UI windows."""

from __future__ import annotations

from dataclasses import dataclass

from rich.padding import Padding
from rich.text import Text

from austere.app.views import TaskPanelRow
from austere.tui import messages
from austere.tui.layout import LABEL_SEP, format_turn_duration
from austere.tui.layout.animation import shimmer_fragments, spinner_frame
from austere.tui.layout.tasks import visible_task_rows
from austere.tui.theme import GLYPHS


@dataclass(frozen=True)
class TurnActivity:
    label: str
    elapsed: float

    def __rich_console__(self, console, options):
        label = self.label[:1].upper() + self.label[1:]
        value = LABEL_SEP.join((label, format_turn_duration(self.elapsed), messages.hint("live.exec.stop_hint")))
        text = Text(f"{spinner_frame(self.elapsed)} ", style="muted")
        for style, char in shimmer_fragments(value, self.elapsed):
            text.append(char, style=style.removeprefix("fg:"))
        yield text


@dataclass(frozen=True)
class TaskList:
    tasks: tuple[TaskPanelRow, ...]

    def __rich_console__(self, console, options):
        visible = visible_task_rows(self.tasks)
        for row in visible:
            glyph = GLYPHS[{"completed": "done", "in_progress": "running"}.get(row.status, "pending")]
            text = Text(f"{glyph} ", style="muted", no_wrap=True, overflow="ellipsis")
            text.append(row.subject, style="muted" if row.status == "completed" else "body")
            if row.status == "completed":
                text.stylize("strike", len(glyph) + 1)
            yield Padding(text, (0, 0, 0, 2))
        if len(visible) < len(self.tasks):
            yield Padding(
                Text(messages.text("live.more", count=len(self.tasks) - len(visible)), style="muted"), (0, 0, 0, 2)
            )
