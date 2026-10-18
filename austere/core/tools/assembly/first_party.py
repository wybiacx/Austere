from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from austere.core.persistence.plan_file import PlanFileStore
from austere.core.persistence.subagent_outputs import SubagentOutputStore
from austere.core.resources import AustereResourceResolver
from austere.core.skills import SkillRegistry, build_skill_provider
from austere.core.tools.contracts.provider import ToolProvider
from austere.core.tools.implementations.filesystem import build_filesystem_provider
from austere.core.tools.implementations.git import build_git_provider
from austere.core.tools.implementations.plan_mode import build_plan_mode_provider
from austere.core.tools.implementations.reminder import ReminderRegistry, build_reminder_provider
from austere.core.tools.implementations.shell import build_execution_provider
from austere.core.tools.implementations.subagent import (
    SubagentExecutor,
    SubagentTaskRegistry,
    build_subagent_provider,
)
from austere.core.tools.implementations.tasks import build_tasks_provider
from austere.core.tools.implementations.user_question import build_user_question_provider
from austere.core.tools.implementations.web import WebFetchService, WebSearchConfig, build_web_provider
from austere.core.tools.providers.composite import CompositeToolProvider


@dataclass(frozen=True)
class FirstPartyToolConfig:
    tool_mode: str = "host"
    workspace: list[str] = field(default_factory=list)
    minimal_env: bool = False
    env_allow: list[str] = field(default_factory=list)
    # Extra sandbox-writable roots (sandbox tool-mode only; the execution
    # provider validates them fail-closed and ignores them in host mode).
    sandbox_writable: list[str] = field(default_factory=list)
    readonly_roots_provider: Callable[[], list[str]] | None = None
    resource_resolver: AustereResourceResolver | None = None
    skill_registry: SkillRegistry | None = None
    task_state_provider: Callable[[], dict[str, Any]] | None = None
    reminder_registry: ReminderRegistry | None = None
    plan_state_provider: Callable[[], dict[str, Any]] | None = None
    # Required alongside plan_state_provider: plan documents live in per-run
    # named plan files (austere://plans/<name>.md), so a plan mode without
    # its file store could be entered but never drafted or exited.
    plan_file_store: PlanFileStore | None = None
    current_run_id: Callable[[], str] | None = None
    # Gates only agent-initiated entry (enter_plan_mode); exit_plan_mode is
    # always registered with the provider so an entered plan mode has an exit.
    enter_plan_mode_enabled: bool = True
    # None = no spawn tool. Subagent runtimes are built with this left unset,
    # which is what caps spawn nesting at one level.
    subagent_executor: SubagentExecutor | None = None
    # Background spawn registry (run_in_background + subagent_kill). None =
    # every explore call runs synchronously on the caller's await chain.
    subagent_registry: SubagentTaskRegistry | None = None
    # Sync-path answer persistence (austere://subagent/<task-id>.md). None =
    # sync explore answers stay inline-only; the background registry carries
    # its own store reference independently.
    subagent_output_store: SubagentOutputStore | None = None
    # Main agents use shell Git; read-only explorers opt into dedicated tools.
    git_tools_enabled: bool = False
    # Strict git scope: also escalate when the DISCOVERED repository root
    # lies outside the workspace (subagent runtimes set this; interactive
    # runtimes keep the monorepo-subdirectory walk-up).
    git_confine_to_workspace: bool = False
    # None = read_file never attaches image content (fail-closed). The app
    # layer injects a closure reporting the resolved model capability
    # vision=True at call time; subagent runtimes leave this unset.
    vision_capability: Callable[[], bool] | None = None
    web_fetch_service: WebFetchService | None = None
    web_search_config: WebSearchConfig | None = None


def build_first_party_provider(config: FirstPartyToolConfig) -> CompositeToolProvider:
    providers: list[ToolProvider] = [
        build_user_question_provider(),
        build_web_provider(config.web_fetch_service, config.web_search_config),
        build_filesystem_provider(
            mode=config.tool_mode,
            workspace=config.workspace,
            readonly_roots_provider=config.readonly_roots_provider,
            resource_resolver=config.resource_resolver,
            vision_capability=config.vision_capability,
        ),
        build_execution_provider(
            mode=config.tool_mode,
            workspace=config.workspace,
            minimal_env=config.minimal_env,
            env_allow=config.env_allow,
            sandbox_writable=config.sandbox_writable,
        ),
    ]
    if config.git_tools_enabled:
        providers.append(
            build_git_provider(
                workspace=config.workspace,
                confine_to_workspace=config.git_confine_to_workspace,
            )
        )
    if config.skill_registry is not None:
        providers.append(build_skill_provider(config.skill_registry))
    if config.subagent_executor is not None:
        providers.append(
            build_subagent_provider(
                config.subagent_executor,
                registry=config.subagent_registry,
                output_store=config.subagent_output_store,
            )
        )
    if config.reminder_registry is not None:
        providers.append(build_reminder_provider(config.reminder_registry))
    if config.task_state_provider is not None:
        providers.append(build_tasks_provider(config.task_state_provider))
    if config.plan_state_provider is not None:
        if config.plan_file_store is None or config.current_run_id is None:
            raise ValueError(
                "plan_state_provider requires plan_file_store and current_run_id: "
                "plan mode drafts into the per-run plan file"
            )
        providers.append(
            build_plan_mode_provider(
                config.plan_state_provider,
                plan_files=config.plan_file_store,
                current_run_id=config.current_run_id,
                enter_enabled=config.enter_plan_mode_enabled,
            )
        )
    return CompositeToolProvider(providers)
