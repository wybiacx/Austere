from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from dotenv import load_dotenv

from austere.app.config import (
    merge_llm_options,
    resolve_config,
    resolve_prompt_profile,
    resolve_provider_model_selection,
    resolve_runtime_settings,
    resolve_safety_review_llm_config,
    resolve_sandbox_writable,
    resolve_time_reminder,
    resolve_web_fetch_llm_config,
    resolve_web_search_config,
)
from austere.app.model_selection import ModelSelection
from austere.app.runtime import AgentRuntimeV2
from austere.app.settings_file import Settings, load_settings
from austere.app.subagent import build_subagent_spawn_executor, resolve_subagent_max_concurrent
from austere.core.persistence import InMemoryRunStore, RunStore, SQLiteRunStore
from austere.core.prompts.model import PromptProfile
from austere.core.prompts.profiles import custom_profile
from austere.core.tools.contracts import ToolProvider
from austere.core.tools.flow.policy import ApprovalMode, build_default_tool_policy
from austere.core.tools.implementations.subagent import SubagentExecutor
from austere.core.tools.providers import ToolSelection, load_mcp_server_configs

ToolMode = Literal["host", "sandbox"]
ApprovalSetting = Literal["manual", "auto_edits", "auto"]
RunStoreSetting = Literal["sqlite", "memory"]
ProviderSetting = Literal["deepseek", "openrouter"]


@dataclass(frozen=True)
class HeadlessRuntimeConfig:
    # provider/model/compact_threshold default to None so an unset value follows
    # setting.json (active / per-model) or the built-in default, mirroring the
    # CLI. provider accepts a built-in preset name or a setting.json alias.
    provider: str | None = None
    model: str | None = None
    workspace: str | Path | Sequence[str | Path] | None = None
    tool_mode: ToolMode = "host"
    approval: ApprovalSetting = "manual"
    max_steps: int | None = None
    token_budget: int | None = None
    compact_threshold: float | None = None
    # LLM retry backoff schedule; None follows setting.json (`retry_delays`
    # runtime key) or the built-in schedule. The length is the retry budget.
    retry_delays: Sequence[float] | None = None
    minimal_env: bool = False
    env_allow: Sequence[str] | None = None
    # Extra sandbox-writable roots. None follows setting.json sandbox.writable
    # (like provider/compact_threshold); an explicit sequence overrides the
    # file as a whole. Only meaningful with tool_mode="sandbox" — dropped
    # otherwise, matching the CLI.
    sandbox_writable: Sequence[str] | None = None
    mcp_config: str | Path | None = None
    tool_selection: ToolSelection | None = None
    # Tool providers supplied by the embedding application (the SDK wraps
    # its HostTool list into one). See RuntimeOptions.extra_tool_providers.
    extra_tool_providers: Sequence[ToolProvider] = ()
    # enter_plan_mode is off by default in headless assembly: without an
    # approval callback the exit_plan_mode review is denied under
    # manual/auto_edits, so agent-initiated plan mode would stop an
    # unattended run early. Enable only with an interaction port that can
    # review plans — or with approval="auto", which auto-approves the plan
    # before the callback (unreviewed execution is the full-auto semantics).
    plan_mode_tool: bool = False
    # Keep exit_plan_mode on the approval callback even under approval="auto"
    # (see PolicySet.review_plans_in_auto). Off here to keep eval/headless
    # auto semantics; the public SDK ClientConfig defaults it on.
    review_plans_in_auto: bool = False
    # Resident prompt profile for the main surface (see
    # AgentRuntimeV2.prompt_profile). Subagent runtimes select "explorer".
    prompt_profile: Literal["react", "explorer"] = "react"
    # Direct custom persona text for the main surface (the SDK channel).
    # Keeps Austere's base interactive-agent identity while replacing the
    # react role+safety layers wholesale; the other framework contract layers
    # and the instruction band stay. Only meaningful with
    # prompt_profile="react"; combining with "explorer" is an error.
    # Precedence: system_prompt > setting.json prompts.active > built-in react.
    system_prompt: str | None = None
    # Register the explore spawn tool (read-only exploration subagents).
    # Subagent runtimes themselves are built with False, which is what caps
    # spawn nesting at one level; embedders can also opt out.
    subagent_tool: bool = True
    # Background spawn capability. Default OFF for headless runtimes: there
    # is no wake doorbell here, so completion notifications surface only at
    # the NEXT turn's begin_turn — a one-shot ask() would end with a spawn
    # confirmation and cancel the exploration at close(). Long-lived
    # multi-turn embedders may opt in with that delivery caveat in mind;
    # with it off every explore call runs synchronously.
    subagent_background: bool = False
    # Register reminder_create/list/cancel. Default OFF for the same reason as
    # subagent_background: a due reminder only matters when the embedder
    # drives idle wake (the SDK's wait_for_wake loop); explorers reject it.
    reminder_tools: bool = False
    # Current-local-time runtime reminder. None follows setting.json
    # context.time_reminder, then defaults on; subagent runtimes set False.
    time_reminder: bool | None = None
    # Strict git scope: escalate git calls whose discovered repository root
    # lies outside the workspace. Subagent runtimes set True so a workspace
    # nested in a larger repository cannot expose sibling content.
    git_confine_to_workspace: bool = False
    # Whether read_file may deliver image files as vision input (see
    # AgentRuntimeV2.tool_vision). The gate additionally requires the resolved
    # model capability vision=True at call time. Subagent runtimes set False.
    tool_vision: bool = True
    run_store: RunStoreSetting = "sqlite"
    # Root replacing ~/.austere for the runs store, memory, and global skills.
    # Each of run_store_path / memory_root / skills_dirs overrides its own
    # namespace; the settings file stays under read_settings/settings_file.
    home: str | Path | None = None
    run_store_path: str | Path | None = None
    memory_enabled: bool = True
    memory_root: str | Path | None = None
    # Global skill tier (replaces <home>/skills); a later directory overrides
    # an earlier same-named skill, and project skills still override both.
    skills_dirs: Sequence[str | Path] | None = None
    # Skill tool + Available Skills manifest, gated together (see
    # AgentRuntimeV2.skills_enabled). Subagent runtimes set False.
    skills_enabled: bool = True
    autosave: bool = True
    env_file: str | Path | None = None
    llm_options: dict[str, Any] | None = None
    # By default the SDK reads ~/.austere/setting.json like the CLI. Set
    # read_settings=False to ignore it (pure explicit-config embedding), or point
    # settings_file at a custom path.
    read_settings: bool = True
    settings_file: str | Path | None = None


def build_headless_runtime(config: HeadlessRuntimeConfig) -> AgentRuntimeV2:
    # The explorer prompt/surface invariant is enforced by the AgentRuntimeV2
    # constructor itself (see _validate_explorer_surface) so a directly
    # constructed runtime cannot bypass it; this factory adds nothing.
    runtime, _ = build_headless_runtime_with_selection(config, model_switching=False)
    return runtime


def build_headless_runtime_with_selection(
    config: HeadlessRuntimeConfig, *, model_switching: bool = True
) -> tuple[AgentRuntimeV2, ModelSelection | None]:
    """Like build_headless_runtime, plus the in-session model catalog (SDK).

    The selection is built from the same settings snapshot, runtime overrides
    and llm_options as the runtime. None means switching is unavailable for
    this configuration; the runtime itself is unaffected.
    """
    if config.env_file is not None:
        load_dotenv(dotenv_path=Path(config.env_file).expanduser(), override=True)

    settings = load_settings(config.settings_file) if config.read_settings else None
    return _assemble_headless(config, settings=settings, model_switching=model_switching)


@dataclass(frozen=True)
class ModelSetup:
    """Provider, model, client config and runtime knobs resolved from one settings snapshot."""

    provider: str
    model: str
    llm_config: dict
    token_budget: int
    compact_threshold: float
    max_steps: int | None
    retry_delays: tuple[float, ...] | None


def resolve_model_setup(
    settings: Settings | None,
    *,
    provider: str | None,
    model: str | None,
    token_budget: int | None = None,
    compact_threshold: float | None = None,
    max_steps: int | None = None,
    retry_delays: Sequence[float] | None = None,
    llm_options: dict[str, Any] | None = None,
) -> ModelSetup:
    # Selection precedence: explicit provider/model > setting.json active > built-in deepseek.
    provider, model = resolve_provider_model_selection(provider, model, settings)
    # Runtime knobs: explicit value > setting.json (model > provider defaults) > default.
    token_budget, compact_threshold, max_steps, retry_delays = resolve_runtime_settings(
        provider,
        token_budget=token_budget,
        compact_threshold=compact_threshold,
        max_steps=max_steps,
        retry_delays=retry_delays,
        settings=settings,
        model=model,
    )
    llm_config = merge_llm_options(resolve_config(provider, model, settings=settings), llm_options)
    return ModelSetup(provider, model, llm_config, token_budget, compact_threshold, max_steps, retry_delays)


def assemble_runtime(
    settings: Settings | None,
    setup: ModelSetup,
    *,
    workspaces: Sequence[str],
    subagent_executor: SubagentExecutor | None,
    time_reminder: bool | None = None,
    **options: Any,
) -> AgentRuntimeV2:
    """Construct the runtime with every settings-derived option filled in.

    Shared by the CLI and headless assembly; callers pass only what differs
    between their entry points (tool mode, persistence, prompt, frontend
    capabilities) as runtime options.
    """

    # Deferred: resolved inside the reviewer's lazy factory so a missing
    # reviewer API key never blocks startup — it degrades to "safety review
    # unavailable" when a command review actually runs.
    def safety_review_llm_config() -> dict | None:
        return resolve_safety_review_llm_config(settings)

    return AgentRuntimeV2(
        llm_config=setup.llm_config,
        model_provider_alias=setup.provider,
        safety_review_llm_config=safety_review_llm_config,
        safety_review_timeout=(
            settings.safety_review.timeout_seconds
            if settings is not None and settings.safety_review is not None
            else None
        ),
        web_fetch_llm_config=lambda: resolve_web_fetch_llm_config(settings),
        web_fetch_timeout=(settings.web_fetch.timeout_seconds if settings and settings.web_fetch else None),
        web_search_config=resolve_web_search_config(settings),
        mcp_workspace=list(workspaces),
        max_auto_steps=setup.max_steps,
        token_budget=setup.token_budget,
        compact_threshold=setup.compact_threshold,
        retry_delays=setup.retry_delays,
        subagent_executor=subagent_executor,
        subagent_max_concurrent=resolve_subagent_max_concurrent(settings),
        time_reminder=resolve_time_reminder(time_reminder, settings),
        **options,
    )


def build_headless_runtime_from_settings(config: HeadlessRuntimeConfig, *, settings: Settings | None) -> AgentRuntimeV2:
    """Assemble from an already-loaded snapshot; None means no settings, not reload."""
    runtime, _ = _assemble_headless(config, settings=settings, model_switching=False)
    return runtime


def _assemble_headless(
    config: HeadlessRuntimeConfig, *, settings: Settings | None, model_switching: bool
) -> tuple[AgentRuntimeV2, ModelSelection | None]:
    setup = resolve_model_setup(
        settings,
        provider=config.provider,
        model=config.model,
        token_budget=config.token_budget,
        compact_threshold=config.compact_threshold,
        max_steps=config.max_steps,
        retry_delays=config.retry_delays,
        llm_options=config.llm_options,
    )
    workspaces = _normalize_workspaces(config.workspace)
    selection: ModelSelection | None = None
    if model_switching:
        try:
            selection = ModelSelection(
                settings=settings,
                provider=setup.provider,
                model=setup.model,
                token_budget=config.token_budget,
                compact_threshold=config.compact_threshold,
                max_steps=config.max_steps,
                retry_delays=tuple(config.retry_delays) if config.retry_delays is not None else None,
                llm_options=config.llm_options,
            )
        except ValueError:
            # A start the catalog cannot represent (e.g. a raw model under a
            # file alias) still runs; it just cannot switch.
            selection = None
    # Main-surface persona: system_prompt > setting.json prompts.active >
    # built-in react. Guarded to the react main surface so explorer subagent
    # runtimes (and any embedder selecting "explorer") are structurally
    # immune to a configured prompts.active.
    if config.system_prompt is not None and config.prompt_profile != "react":
        raise ValueError(
            "system_prompt replaces the react main surface; it cannot combine with prompt_profile='explorer'"
        )
    prompt_profile: Literal["react", "explorer"] | PromptProfile = config.prompt_profile
    if config.system_prompt is not None:
        prompt_profile = custom_profile(config.system_prompt, source="HeadlessRuntimeConfig.system_prompt")
    elif config.prompt_profile == "react":
        resolved_profile = resolve_prompt_profile(None, settings)
        if resolved_profile is not None:
            prompt_profile = resolved_profile
    policy = build_default_tool_policy()
    policy.approval_mode = _approval_mode(config.approval)
    policy.review_plans_in_auto = config.review_plans_in_auto
    home = Path(config.home).expanduser() if config.home is not None else Path.home() / ".austere"
    run_store_path = Path(config.run_store_path).expanduser() if config.run_store_path is not None else home
    memory_root = Path(config.memory_root).expanduser() if config.memory_root is not None else home / "memory"
    if isinstance(config.skills_dirs, str | Path):
        raise ValueError("skills_dirs must be a sequence of directories, not a single path")
    if config.skills_dirs is not None:
        skill_roots = [Path(path).expanduser() for path in config.skills_dirs]
    else:
        skill_roots = [home / "skills"]

    sandbox_writable = resolve_sandbox_writable(
        list(config.sandbox_writable) if config.sandbox_writable is not None else None,
        settings,
    )
    if config.tool_mode != "sandbox":
        sandbox_writable = []

    subagent_executor = (
        build_subagent_spawn_executor(
            settings=settings,
            parent_provider=setup.provider,
            parent_model=setup.model,
            workspaces=[str(path) for path in workspaces],
            # Inheriting subagents follow an in-session switch, like the CLI.
            parent_selection=selection.parent_selection if selection is not None else None,
            skill_roots=skill_roots,
        )
        if config.subagent_tool
        else None
    )

    runtime = assemble_runtime(
        settings,
        setup,
        workspaces=[str(path) for path in workspaces],
        subagent_executor=subagent_executor,
        policy=policy,
        tool_mode=config.tool_mode,
        instruction_cwd=workspaces[0],
        minimal_env=config.minimal_env,
        env_allow=list(config.env_allow or []),
        sandbox_writable=sandbox_writable,
        autosave=config.autosave,
        run_store_path=run_store_path,
        memory_enabled=config.memory_enabled,
        memory_root=memory_root,
        global_skill_roots=skill_roots,
        skills_enabled=config.skills_enabled,
        run_store=build_run_store(config.run_store, run_store_path),
        mcp_server_configs=load_mcp_server_configs(str(config.mcp_config)) if config.mcp_config else None,
        tool_selection=config.tool_selection,
        extra_tool_providers=config.extra_tool_providers,
        plan_mode_tool=config.plan_mode_tool,
        prompt_profile=prompt_profile,
        subagent_background=config.subagent_background,
        reminder_tools=config.reminder_tools,
        time_reminder=config.time_reminder,
        git_confine_to_workspace=config.git_confine_to_workspace,
        tool_vision=config.tool_vision,
    )
    return runtime, selection


def _normalize_workspaces(workspace: str | Path | Sequence[str | Path] | None) -> list[Path]:
    if workspace is None:
        return [Path.cwd()]
    if isinstance(workspace, str | Path):
        values: Sequence[str | Path] = [workspace]
    else:
        values = workspace
    paths = [Path(value).expanduser() for value in values]
    if not paths:
        return [Path.cwd()]
    return paths


def _approval_mode(approval: ApprovalSetting) -> ApprovalMode:
    try:
        return ApprovalMode(approval)
    except ValueError:
        raise ValueError(f"unknown approval setting: {approval}") from None


def build_run_store(kind: RunStoreSetting, path: Path) -> RunStore | None:
    if kind == "memory":
        return InMemoryRunStore()
    if kind == "sqlite":
        return SQLiteRunStore(path)
    raise ValueError(f"unknown run store: {kind}")
