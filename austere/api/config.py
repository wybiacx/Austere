from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, Literal

from austere.app.factory import ApprovalSetting, HeadlessRuntimeConfig, RunStoreSetting, ToolMode
from austere.core.tools.providers import ToolSelection

# ClientConfig fields that are not HeadlessRuntimeConfig fields of the same name.
_SDK_ONLY_FIELDS = frozenset({"on_denied", "auto_plan", "background_explore", "reminders"})


@dataclass(frozen=True)
class ClientConfig:
    workspace: str | Path | Sequence[str | Path] | None = None
    provider: str | None = None
    model: str | None = None
    system_prompt: str | None = None
    tool_mode: ToolMode = "host"
    approval: ApprovalSetting = "manual"
    on_denied: Literal["stop", "continue"] = "stop"
    # Let the agent enter plan mode on its own (registers enter_plan_mode).
    auto_plan: bool = False
    # Under approval="auto", still send exit_plan_mode to on_approval.
    review_plans_in_auto: bool = True
    max_steps: int | None = None
    token_budget: int | None = None
    compact_threshold: float | None = None
    retry_delays: Sequence[float] | None = None
    minimal_env: bool = False
    env_allow: Sequence[str] | None = None
    sandbox_writable: Sequence[str] | None = None
    mcp_config: str | Path | None = None
    tool_selection: ToolSelection | None = None
    run_store: RunStoreSetting = "sqlite"
    home: str | Path | None = None
    run_store_path: str | Path | None = None
    memory_enabled: bool = True
    memory_root: str | Path | None = None
    skills_dirs: Sequence[str | Path] | None = None
    autosave: bool = True
    env_file: str | Path | None = None
    llm_options: dict[str, Any] | None = None
    read_settings: bool = True
    settings_file: str | Path | None = None
    # Let explore run in the background (adds run_in_background and
    # subagent_kill). Completions arrive as notifications the host wakes on;
    # rejected by the one-shot austere.ask(), which would cancel them.
    background_explore: bool = False
    # Give the agent reminder_create/list/cancel. Due reminders reach it via
    # wait_for_wake(); in-process only. Rejected by the one-shot ask().
    reminders: bool = False
    # Current-local-time runtime reminder behind each user message. None
    # follows setting.json context.time_reminder (when read), then on.
    time_reminder: bool | None = None

    def to_runtime_config(self) -> HeadlessRuntimeConfig:
        if self.on_denied not in {"stop", "continue"}:
            raise ValueError("on_denied must be 'stop' or 'continue'")
        if self.max_steps is not None and (type(self.max_steps) is not int or self.max_steps <= 0):
            raise ValueError("max_steps must be a positive integer")
        return HeadlessRuntimeConfig(
            **{f.name: getattr(self, f.name) for f in fields(self) if f.name not in _SDK_ONLY_FIELDS},
            plan_mode_tool=self.auto_plan,
            subagent_background=self.background_explore,
            reminder_tools=self.reminders,
        )
