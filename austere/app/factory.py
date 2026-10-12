from __future__ import annotations

import time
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
    resolve_web_fetch_llm_config,
)
from austere.app.model_selection import ModelSelection
from austere.app.runtime import AgentRuntimeV2
from austere.app.settings_file import Settings, load_settings
from austere.app.subagent import build_subagent_spawn_executor, resolve_subagent_max_concurrent
from austere.core.instructions import InstructionBundle
from austere.core.orchestration.metadata import require_graph_metadata
from austere.core.persistence import (
    GraphMetadata,
    IncrementalRunStore,
    RunCheckpoint,
    RunCheckpointRecord,
    RunSnapshot,
    RunStore,
    SavedRunRecord,
    SQLiteRunStore,
    WorkspaceMutation,
    snapshot_run,
)
from austere.core.persistence.checkpoint import CheckpointKind
from austere.core.persistence.rollback_memory import MemoryRollbackMixin
from austere.core.prompts.model import PromptProfile
from austere.core.prompts.profiles import custom_profile
from austere.core.runtime.run import Run
from austere.core.tools.flow.policy import ApprovalMode, build_default_tool_policy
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


class InMemoryRunStore(MemoryRollbackMixin, IncrementalRunStore):
    def __init__(self) -> None:
        self._init_rollback()
        self._snapshots: dict[str, RunSnapshot] = {}
        self._checkpoints: dict[str, list[RunCheckpoint]] = {}
        self._mutations: dict[str, list[WorkspaceMutation]] = {}

    def save(self, snapshot: RunSnapshot) -> None:
        self._guard_memory_write(snapshot.run_id)
        self._snapshots[snapshot.run_id] = snapshot

    def save_checkpoint(
        self,
        run: Run,
        *,
        graph_name: str = "",
        graph_version: int = 1,
        graph_metadata: GraphMetadata | None = None,
        runtime_instructions: InstructionBundle | None = None,
    ) -> None:
        existing = self._snapshots.get(run.id)
        self.save(
            snapshot_run(
                run,
                graph_name=graph_name,
                graph_version=graph_version,
                graph_metadata=graph_metadata,
                runtime_instructions=runtime_instructions,
                created_at=existing.created_at if existing is not None else None,
            )
        )

    def load(self, run_id: str) -> RunSnapshot:
        try:
            return self._snapshots[run_id]
        except KeyError as exc:
            raise FileNotFoundError(run_id) from exc

    def list(self) -> list[RunSnapshot]:
        return list(self._snapshots.values())

    def list_records(self) -> list[SavedRunRecord]:
        return [_memory_record(snapshot) for snapshot in self._snapshots.values()]

    def list_resumable_records(self, workspace_keys: tuple[str, ...], *, limit: int) -> list[SavedRunRecord]:
        records = [
            record
            for record in self.list_records()
            if (record.status == "waiting" or (record.status == "incomplete" and record.current_node != "-"))
            and _memory_record_matches_workspace_keys(record, workspace_keys)
        ]
        records.sort(key=lambda record: record.updated_at, reverse=True)
        return records[:limit]

    def delete(self, run_id: str) -> None:
        self._rollback_operations.pop(run_id, None)
        self._rollback_revisions.pop(run_id, None)
        self._snapshots.pop(run_id, None)
        self._checkpoints.pop(run_id, None)
        self._mutations.pop(run_id, None)

    def save_run_checkpoint(self, checkpoint: RunCheckpoint) -> None:
        self._guard_memory_write(checkpoint.run_id)
        checkpoints = self._checkpoints.setdefault(checkpoint.run_id, [])
        self._checkpoints[checkpoint.run_id] = [
            existing for existing in checkpoints if existing.checkpoint_id != checkpoint.checkpoint_id
        ]
        self._checkpoints[checkpoint.run_id].append(checkpoint)
        self._checkpoints[checkpoint.run_id].sort(key=lambda item: item.sequence)

    def save_run_checkpoint_marker(
        self,
        run: Run,
        *,
        checkpoint_id: str,
        sequence: int,
        kind: CheckpointKind,
        graph_name: str = "",
        graph_version: int = 1,
        graph_metadata: GraphMetadata | None = None,
        runtime_instructions: InstructionBundle | None = None,
        summary: str = "",
        created_at: float | None = None,
    ) -> RunCheckpointRecord:
        created = time.time() if created_at is None else created_at
        existing = self._snapshots.get(run.id)
        metadata = require_graph_metadata(graph_metadata, owner="InMemoryRunStore checkpoint graph_metadata")
        checkpoint = RunCheckpoint(
            checkpoint_id=checkpoint_id,
            run_id=run.id,
            sequence=sequence,
            kind=kind,
            snapshot=snapshot_run(
                run,
                graph_name=graph_name,
                graph_version=graph_version,
                graph_metadata=metadata,
                runtime_instructions=runtime_instructions,
                created_at=existing.created_at if existing is not None else created,
                updated_at=created,
            ),
            graph_metadata=metadata,
            summary=summary,
            created_at=created,
        )
        self.save_run_checkpoint(checkpoint)
        return RunCheckpointRecord.from_checkpoint(checkpoint)

    def list_run_checkpoints(self, run_id: str) -> list[RunCheckpointRecord]:
        return [RunCheckpointRecord.from_checkpoint(checkpoint) for checkpoint in self._checkpoints.get(run_id, [])]

    def load_run_checkpoint(self, run_id: str, checkpoint_id: str) -> RunCheckpoint:
        for checkpoint in self._checkpoints.get(run_id, []):
            if checkpoint.checkpoint_id == checkpoint_id:
                return checkpoint
        raise FileNotFoundError(checkpoint_id)

    def next_run_checkpoint_sequence(self, run_id: str) -> int:
        checkpoints = self.list_run_checkpoints(run_id)
        if not checkpoints:
            return 1
        return max(checkpoint.sequence for checkpoint in checkpoints) + 1

    def record_workspace_mutation(self, mutation: WorkspaceMutation) -> None:
        self._guard_memory_write(mutation.run_id)
        mutations = self._mutations.setdefault(mutation.run_id, [])
        if not any(existing.mutation_id == mutation.mutation_id for existing in mutations):
            mutations.append(mutation)

    def list_workspace_mutations(
        self, run_id: str, *, after_sequence: int = -1, strict: bool = False
    ) -> list[WorkspaceMutation]:
        checkpoint_sequences = {
            checkpoint.checkpoint_id: checkpoint.sequence for checkpoint in self.list_run_checkpoints(run_id)
        }
        return [
            mutation
            for mutation in self._mutations.get(run_id, [])
            if checkpoint_sequences.get(mutation.checkpoint_id, -1) >= after_sequence
        ]

    def prune_rollback_history(self, run_id: str, *, from_sequence: int) -> None:
        self._guard_memory_write(run_id)
        checkpoint_sequences = {
            checkpoint.checkpoint_id: checkpoint.sequence for checkpoint in self.list_run_checkpoints(run_id)
        }
        self._mutations[run_id] = [
            mutation
            for mutation in self._mutations.get(run_id, [])
            if 0 <= checkpoint_sequences.get(mutation.checkpoint_id, -1) < from_sequence
        ]
        self._checkpoints[run_id] = [
            checkpoint for checkpoint in self._checkpoints.get(run_id, []) if checkpoint.sequence <= from_sequence
        ]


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


def _build_headless_runtime(config: HeadlessRuntimeConfig, *, settings: Settings | None) -> AgentRuntimeV2:
    """Assemble from an already-loaded snapshot; None means no settings, not reload."""
    runtime, _ = _assemble_headless(config, settings=settings, model_switching=False)
    return runtime


def _assemble_headless(
    config: HeadlessRuntimeConfig, *, settings: Settings | None, model_switching: bool
) -> tuple[AgentRuntimeV2, ModelSelection | None]:
    # Selection precedence: explicit provider/model > setting.json active > built-in deepseek.
    provider, model = resolve_provider_model_selection(config.provider, config.model, settings)
    # Runtime knobs: explicit config field > setting.json (model > provider defaults) > default.
    token_budget, compact_threshold, max_steps, retry_delays = resolve_runtime_settings(
        provider,
        token_budget=config.token_budget,
        compact_threshold=config.compact_threshold,
        max_steps=config.max_steps,
        retry_delays=config.retry_delays,
        settings=settings,
        model=model,
    )
    workspaces = _normalize_workspaces(config.workspace)
    llm_config = resolve_config(provider, model, settings=settings)
    llm_config = merge_llm_options(llm_config, config.llm_options)
    selection: ModelSelection | None = None
    if model_switching:
        try:
            selection = ModelSelection(
                settings=settings,
                provider=provider,
                model=model,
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

    # Deferred: resolved inside the reviewer's lazy factory so a missing
    # reviewer API key never blocks headless builds — it degrades to "safety
    # review unavailable" when a command review actually runs.
    def safety_review_llm_config() -> dict | None:
        return resolve_safety_review_llm_config(settings)

    safety_review_timeout = (
        settings.safety_review.timeout_seconds if settings is not None and settings.safety_review is not None else None
    )

    sandbox_writable = resolve_sandbox_writable(
        list(config.sandbox_writable) if config.sandbox_writable is not None else None,
        settings,
    )
    if config.tool_mode != "sandbox":
        sandbox_writable = []

    subagent_executor = (
        build_subagent_spawn_executor(
            settings=settings,
            parent_provider=provider,
            parent_model=model,
            workspaces=[str(path) for path in workspaces],
            # Inheriting subagents follow an in-session switch, like the CLI.
            parent_selection=selection.parent_selection if selection is not None else None,
            skill_roots=skill_roots,
        )
        if config.subagent_tool
        else None
    )

    runtime = AgentRuntimeV2(
        llm_config=llm_config,
        model_provider_alias=provider,
        policy=policy,
        safety_review_llm_config=safety_review_llm_config,
        safety_review_timeout=safety_review_timeout,
        web_fetch_llm_config=lambda: resolve_web_fetch_llm_config(settings),
        web_fetch_timeout=(settings.web_fetch.timeout_seconds if settings and settings.web_fetch else None),
        tool_mode=config.tool_mode,
        mcp_workspace=[str(path) for path in workspaces],
        instruction_cwd=workspaces[0],
        max_auto_steps=max_steps,
        token_budget=token_budget,
        compact_threshold=compact_threshold,
        retry_delays=retry_delays,
        minimal_env=config.minimal_env,
        env_allow=list(config.env_allow or []),
        sandbox_writable=sandbox_writable,
        autosave=config.autosave,
        run_store_path=run_store_path,
        memory_enabled=config.memory_enabled,
        memory_root=memory_root,
        global_skill_roots=skill_roots,
        skills_enabled=config.skills_enabled,
        run_store=_build_run_store(config.run_store, run_store_path),
        mcp_server_configs=load_mcp_server_configs(str(config.mcp_config)) if config.mcp_config else None,
        tool_selection=config.tool_selection,
        plan_mode_tool=config.plan_mode_tool,
        prompt_profile=prompt_profile,
        subagent_executor=subagent_executor,
        subagent_background=config.subagent_background,
        reminder_tools=config.reminder_tools,
        subagent_max_concurrent=resolve_subagent_max_concurrent(settings),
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


def _build_run_store(kind: RunStoreSetting, path: Path) -> RunStore | None:
    if kind == "memory":
        return InMemoryRunStore()
    if kind == "sqlite":
        return SQLiteRunStore(path)
    raise ValueError(f"unknown run store: {kind}")


def _memory_record(snapshot: RunSnapshot) -> SavedRunRecord:
    state = snapshot.state
    data = state.get("data") or {}
    status = "done" if state.get("done") else "incomplete"
    if bool(data.get("awaiting_human")) and not bool(data.get("human_input_ready")):
        status = "waiting"
    metadata = snapshot.graph.metadata
    workspace_values = metadata.workspaces or ((metadata.cwd,) if metadata.cwd else ())
    return SavedRunRecord(
        run_id=snapshot.run_id,
        graph_name=snapshot.graph.name or "-",
        status=status,
        current_node=str(state.get("current_node") or "-"),
        created_at=snapshot.created_at,
        updated_at=snapshot.updated_at,
        workspace=workspace_values[0] if workspace_values else "",
        snapshot_path=Path("<memory>") / snapshot.run_id,
        workspaces=workspace_values,
    )


def _memory_record_matches_workspace_keys(record: SavedRunRecord, workspace_keys: tuple[str, ...]) -> bool:
    if not workspace_keys:
        return True
    record_workspaces = record.workspaces or ((record.workspace,) if record.workspace else ())
    return any(
        str(Path(workspace).expanduser().resolve(strict=False)) in workspace_keys for workspace in record_workspaces
    )
