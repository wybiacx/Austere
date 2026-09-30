"""Compact task ordering shared by retained history and legacy controls."""

from __future__ import annotations

from austere.app.views import TaskPanelRow

TASK_PANEL_MAX_ROWS = 4


def visible_task_rows(panel: tuple[TaskPanelRow, ...]) -> list[TaskPanelRow]:
    drop = max(0, len(panel) - TASK_PANEL_MAX_ROWS)
    visible = []
    for row in panel:
        if drop and row.status == "completed":
            drop -= 1
        else:
            visible.append(row)
    return visible[:TASK_PANEL_MAX_ROWS]
