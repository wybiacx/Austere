"""Slash-command selectors; only view models cross the frontend boundary.

The adapter supplies the modal input primitive; this module never imports it.
"""

from __future__ import annotations

from datetime import datetime

from austere.app.views import (
    CheckpointsView,
    ModelRow,
    ModelsView,
    ModelSwitchView,
    ReasoningOptionsView,
    RunRow,
    RunsView,
)
from austere.tui import messages
from austere.tui.display import get_display
from austere.tui.layout import LABEL_SEP


async def select_model(ui, view: ModelsView) -> ModelRow | None:
    get_display().hide()
    choices = [
        (
            str(index),
            messages.text(
                "adapter.model.choice",
                provider=row.provider,
                alias=row.model,
                model=row.model_name,
                current=messages.text("adapter.model.current") if row.current else "",
                sep=LABEL_SEP,
            ),
        )
        for index, row in enumerate(view.models, start=1)
    ]
    if not choices:
        return None
    selected = await ui._select_prompt(
        messages.text("adapter.model.title", reasoning=view.reasoning),
        choices,
        default_index=next((i for i, row in enumerate(view.models) if row.current), 0),
        allow_approval_mode_cycle=False,
        page_size=7,
    )
    return dict(zip((value for value, _ in choices), view.models, strict=True)).get(selected)


async def select_reasoning(ui, view: ReasoningOptionsView) -> str | None:
    get_display().hide()
    if view.model is None or not view.options:
        return None
    if len(view.options) == 1:
        ui.print_info(messages.text("adapter.model.default_only"))
    choices = [
        (
            str(index),
            messages.text("adapter.model.default", reasoning=view.default_reasoning) if option == "default" else option,
        )
        for index, option in enumerate(view.options, start=1)
    ]
    selected = await ui._select_prompt(
        messages.text("adapter.model.reasoning_title", model=view.model.model_name),
        choices,
        default_index=view.options.index(view.selected) if view.selected in view.options else 0,
        allow_approval_mode_cycle=False,
        page_size=7,
    )
    return dict(zip((value for value, _ in choices), view.options, strict=True)).get(selected)


async def confirm_model(ui, view: ModelSwitchView) -> bool:
    selected = await ui._select_prompt(
        messages.text("adapter.model.confirm", model=view.model, reasoning=view.reasoning, provider=view.provider),
        [("apply", messages.text("adapter.model.apply")), ("cancel", messages.text("controls.select.cancel"))],
        allow_approval_mode_cycle=False,
    )
    return selected == "apply"


def print_model_result(ui, view: ModelSwitchView) -> None:
    keys = {
        "changed": "adapter.model.result.changed",
        "unchanged": "adapter.model.result.unchanged",
        "canceled": "adapter.model.result.canceled",
        "unavailable": "adapter.model.result.unavailable",
        "busy": "adapter.model.result.busy",
        "paused": "adapter.model.result.paused",
        "images": "adapter.model.result.images",
        "context_budget": "adapter.model.result.context_budget",
        "reasoning_unavailable": "adapter.model.result.reasoning_unavailable",
        "config_error": "adapter.model.result.config_error",
        "prepare_error": "adapter.model.result.prepare_error",
        "cleanup_warning": "adapter.model.result.cleanup_warning",
        "usage": "adapter.model.result.usage",
    }
    if view.operation == "effort":
        keys.update(
            {
                "changed": "adapter.effort.result.changed",
                "unchanged": "adapter.effort.result.unchanged",
                "canceled": "adapter.effort.result.canceled",
                "unavailable": "adapter.effort.result.unavailable",
                "busy": "adapter.effort.result.busy",
                "paused": "adapter.effort.result.paused",
                "prepare_error": "adapter.effort.result.prepare_error",
                "cleanup_warning": "adapter.effort.result.cleanup_warning",
                "default_only": "adapter.effort.result.default_only",
                "invalid_option": "adapter.effort.result.invalid_option",
            }
        )
    text = messages.text(
        keys.get(view.code, keys["prepare_error"]),
        model=view.model,
        reasoning=view.reasoning,
        error_type=view.error_type,
        sep=LABEL_SEP,
        options=LABEL_SEP.join(view.options),
    )
    if view.code in {"changed", "unchanged", "canceled", "cleanup_warning", "default_only"}:
        ui.print_info(text)
    else:
        ui.print_error(text)
    if view.vision_unknown:
        ui.print_info(messages.text("adapter.model.vision_unknown"))


async def select_run(ui, view: RunsView) -> str | None:
    get_display().hide()
    choices = [(run.run_id, _run_selection_label(run)) for run in view.runs]
    if not choices:
        return None
    return await ui._select_prompt(
        messages.text("adapter.select.run.title"),
        choices,
        default_index=0,
        allow_approval_mode_cycle=False,
        page_size=5,
    )


async def select_checkpoint(ui, view: CheckpointsView) -> str | None:
    get_display().hide()
    choices = [(str(index), checkpoint.label) for index, checkpoint in enumerate(view.checkpoints, start=1)]
    if not choices:
        return None
    selected = await ui._select_prompt(
        messages.text("adapter.select.checkpoint.title"),
        choices,
        default_index=0,
        allow_approval_mode_cycle=False,
    )
    if selected is None:
        return None
    try:
        return view.checkpoints[int(selected) - 1].checkpoint_id
    except (ValueError, IndexError):
        return None


def _run_selection_label(run: RunRow) -> str:
    summary = f"{LABEL_SEP}{run.summary[:70]}" if run.summary else ""
    return f"{run.run_id[:8]}{LABEL_SEP}{run.status}{LABEL_SEP}{_format_time(run.updated_at)}{summary}"


def _format_time(ts: float) -> str:
    if ts <= 0:
        return "-"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
