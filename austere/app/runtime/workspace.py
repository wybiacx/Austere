"""Workspace identity, memory and skill roots, and the runtime instruction bundle.

The ownership flag keeps its meaning everywhere: a bundle supplied by the
caller (``instructions=...``) is never overwritten by re-resolution. The
``AdaptiveHistoryBuilder`` returned by :meth:`WorkspaceService.build_context_builders`
must be registered by the caller as the same instance for gate, llm and
compact; it is built once per call here.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from pathlib import Path

from austere.app.runtime.models import ModelService
from austere.app.runtime.options import RuntimeOptions
from austere.app.runtime.state import RunSlot, RuntimeResources
from austere.core.context import CalibrationAnchor, TiktokenCounter, latest_calibration_anchor
from austere.core.context.builders.adaptive import AdaptiveHistoryBuilder
from austere.core.context.builders.base import ContextBuilder
from austere.core.instructions import (
    InstructionBundle,
    InstructionSource,
    resolve_instructions,
    runtime_instruction_sources,
)
from austere.core.llm.messages import LLMToolSchema
from austere.core.orchestration.metadata import GraphMetadata
from austere.core.persistence import SavedRunRecord
from austere.core.prompts.model import PromptLayer, PromptProfile
from austere.core.prompts.profiles import explorer_profile, react_profile
from austere.core.skills import builtin_skills_root, skill_manifest_instruction
from austere.core.tools.assembly import first_party_tool_instruction_sources
from austere.core.tools.implementations.plan_mode import ENTER_PLAN_MODE_TOOL, plan_mode_tool_instruction
from austere.core.tools.implementations.subagent import SUBAGENT_TOOL_NAME, subagent_tool_instruction

# Resident profile factories for the main surface, selected by the
# prompt_profile option when it is a name; a PromptProfile object (a custom
# user persona) is used directly. Planning changes history reminders, not the
# profile; the compactor remains a generic transcript compressor.
_MAIN_PROFILE_FACTORIES = {
    "react": react_profile,
    "explorer": explorer_profile,
}


def resolve_instruction_workspaces(mcp_workspace: Sequence[str] | None, cwd: Path) -> tuple[Path, ...]:
    if mcp_workspace:
        workspaces = tuple(Path(path).expanduser().resolve(strict=False) for path in mcp_workspace)
    else:
        workspaces = (cwd.expanduser().resolve(strict=False),)
    return workspaces or (cwd.expanduser().resolve(strict=False),)


def derive_project_memory_id(workspace: Path) -> str:
    identity = project_identity_path(workspace)
    return hashlib.sha256(str(identity).encode("utf-8")).hexdigest()[:16]


def project_identity_path(workspace: Path) -> Path:
    resolved = workspace.expanduser().resolve(strict=False)
    for candidate in (resolved, *resolved.parents):
        if (candidate / ".git").exists():
            return candidate.resolve(strict=False)
    return resolved


def write_memory_index_if_missing(path: Path, content: str) -> None:
    if path.exists():
        return
    path.write_text(content, encoding="utf-8")


def normalize_workspace_key(path: str) -> str:
    return str(Path(path).expanduser().resolve(strict=False))


class WorkspaceService:
    def __init__(self, options: RuntimeOptions, slot: RunSlot, models: ModelService) -> None:
        self._options = options
        self._slot = slot
        self._models = models
        self._resources: RuntimeResources | None = None
        self.cwd: Path = (
            (Path(options.instruction_cwd) if options.instruction_cwd is not None else Path.cwd())
            .expanduser()
            .resolve(strict=False)
        )
        self.roots: tuple[Path, ...] = resolve_instruction_workspaces(options.mcp_workspace, self.cwd)
        self.project_memory_id = derive_project_memory_id(self.roots[0])
        self.memory_initialization_error: str | None = None
        self.instructions: InstructionBundle | None = options.instructions
        # True only when the runtime auto-resolved its own instruction bundle
        # (constructed with instructions=None). A caller-provided bundle is owned by
        # the caller and must not be overwritten by runtime re-resolution.
        self.owns_instructions = False
        if options.memory_enabled:
            self.bootstrap_memory_store()

    def attach(self, resources: RuntimeResources) -> None:
        """Bind the shared stores (built from this service's roots), then resolve
        the instruction bundle if the caller did not supply one."""
        self._resources = resources
        if self.instructions is None:
            self.instructions = self.resolve()
            self.owns_instructions = True

    @property
    def resources(self) -> RuntimeResources:
        assert self._resources is not None, "WorkspaceService used before attach()"
        return self._resources

    # --- roots and identities ---

    def workspace_dirs(self) -> list[Path]:
        return list(self.roots)

    def memory_root(self) -> Path:
        if self._options.memory_root is not None:
            return Path(self._options.memory_root).expanduser().resolve(strict=False)
        return (Path.home() / ".austere" / "memory").resolve(strict=False)

    def skills_root_paths(self) -> tuple[Path, ...]:
        if self._options.global_skill_roots is not None:
            return tuple(Path(root).expanduser().resolve(strict=False) for root in self._options.global_skill_roots)
        return ((Path.home() / ".austere" / "skills").resolve(strict=False),)

    def current_workspace_id(self) -> str:
        return self.project_memory_id

    def bootstrap_memory_store(self) -> None:
        root = self.memory_root()
        try:
            (root / "global").mkdir(parents=True, exist_ok=True)
            write_memory_index_if_missing(
                root / "index.md",
                "# Austere Memory Index\n\n"
                "- global/: Cross-project user preferences and durable context.\n"
                "- projects/: Project-specific memory keyed by workspace id.\n",
            )
            write_memory_index_if_missing(
                root / "global" / "index.md",
                "# Global Memory Index\n\n"
                "- preferences.md: Durable user preferences.\n"
                "- workflows.md: Cross-project workflows.\n"
                "- profile.md: Long-lived user context.\n",
            )
            self.memory_initialization_error = None
        except OSError as exc:
            self.memory_initialization_error = exc.__class__.__name__

    def readonly_roots(self) -> list[str]:
        # Skill roots sit outside the workspace (built-in ships in the package,
        # global roots default to ~/.austere/skills), so expose them read-only here
        # to let read_file load a skill's bundled files. Project skills already
        # live inside the workspace, so they are not (and must not be) added —
        # that would make them unwritable.
        resources = self.resources
        run_id = self._slot.run.id
        roots = [str(builtin_skills_root()), *(str(root) for root in self.skills_root_paths())]
        if resources.tool_output_store is not None:
            roots.append(str(resources.tool_output_store.output_dir(run_id)))
        # The plan file is readable by real path but writable only through the
        # plan-mode tools — write_file/update_file at the bare path is refused
        # here, matching the read-only austere://plans/ resource handler.
        roots.append(str(resources.plan_file_store.plan_dir(run_id)))
        # Same deal for subagent answers: the explore tool's completion paths
        # (background registry finish + sync return) are the only writers,
        # matching the read-only austere://subagent/ handler.
        roots.append(str(resources.subagent_output_store.output_dir(run_id)))
        roots.append(str(resources.web_page_store.output_dir(run_id)))
        return roots

    def snapshot_metadata(self) -> GraphMetadata:
        return GraphMetadata(
            cwd=str(self.cwd.resolve(strict=False)),
            workspaces=tuple(str(path.resolve(strict=False)) for path in self.workspace_dirs()),
            tool_mode=self._options.effective_tool_mode(),
        )

    def current_workspace_keys(self) -> list[str]:
        metadata = self.snapshot_metadata()
        if metadata.workspaces:
            return [normalize_workspace_key(path) for path in metadata.workspaces]
        return [normalize_workspace_key(metadata.cwd)]

    def record_matches_current_workspace(self, record: SavedRunRecord) -> bool:
        current_workspaces = set(self.current_workspace_keys())
        record_workspaces = record.workspaces or ((record.workspace,) if record.workspace else ())
        return any(normalize_workspace_key(workspace) in current_workspaces for workspace in record_workspaces)

    # --- instruction bundle ---

    @property
    def instruction_layers(self) -> tuple[PromptLayer, ...]:
        return self.instructions.layers if self.instructions is not None else ()

    def resolve(self) -> InstructionBundle:
        options = self._options
        workspaces = self.workspace_dirs()
        sources = runtime_instruction_sources(
            cwd=self.cwd,
            llm_config=self._models.llm_config,
            external_mcp_enabled=bool(options.mcp_server_configs),
            tool_mode=options.effective_tool_mode(),
            workspaces=workspaces,
            minimal_env=options.minimal_env,
            env_allow=options.env_allow,
            sandbox_writable=options.sandbox_writable,
            execution_tools_enabled=options.execution_tools_enabled(),
            memory_root=self.memory_root() if options.memory_enabled else None,
            current_project_memory_uri=(
                f"austere://memory/projects/{self.current_workspace_id()}/" if options.memory_enabled else None
            ),
            memory_initialization_error=self.memory_initialization_error,
        )
        if options.skills_enabled:
            manifest = skill_manifest_instruction(self.resources.skill_registry.descriptors())
            if manifest is not None:
                sources = (*sources, manifest)
        # Tool guidance is deliberately NOT part of this bundle: it follows each
        # surface's actually-listed tools and is appended per surface in
        # build_context_builders (the bundle resolves at construction, before
        # the executor and its tool listing exist).
        return resolve_instructions(
            sources,
            metadata={"cwd": str(self.cwd), "workspaces": [str(path) for path in workspaces]},
        )

    def refresh(self) -> None:
        """Re-resolve runtime instruction sources from the current host state.

        Runtime-owned instruction bundles are captured when a new run starts
        and stay stable across the run's ordinary turns (no per-turn refresh,
        keeping the system prompt prefix cache-friendly). Loading a run and
        rollback call this instead of restoring the snapshot's frozen bundle so
        the prompt always describes this process's actual execution
        environment — most importantly the effective tool mode and its
        sandbox/host guidance — rather than the environment the run was
        started under. It does not re-scan skill directories; that remains
        :meth:`reload_skills`'s job.

        No-op when the instruction bundle was supplied by the caller
        (``instructions=...``): that bundle is caller-owned and must not be
        silently replaced with workspace-discovered layers."""
        if not self.owns_instructions:
            return
        self.instructions = self.resolve()

    def adopt_snapshot_instructions(self, bundle: InstructionBundle | None) -> None:
        """Install a restored run's frozen bundle; caller-owned bundles stay."""
        if self.owns_instructions:
            self.instructions = bundle

    def snapshot_instructions(self) -> InstructionBundle | None:
        if not self.owns_instructions:
            return None
        return self.instructions

    def reload_skills(self) -> None:
        """Re-scan skill directories and refresh only the skill manifest layer.

        Refreshes the registry cache and the skill manifest so newly added or
        edited skills become visible to the skill command, the skill tool, and
        the LLM's ``Available Skills`` list. Project, environment, memory, and
        shared tool instruction layers are intentionally kept stable for the
        loaded run."""
        registry = self.resources.skill_registry
        registry.reload()
        if not self.owns_instructions or self.instructions is None:
            return
        manifest = skill_manifest_instruction(registry.descriptors()) if self._options.skills_enabled else None
        manifest_layer = manifest.to_prompt_layer() if manifest is not None else None
        layers = tuple(layer for layer in self.instructions.layers if layer.name != "instructions.skills")
        if manifest_layer is not None:
            layers = (*layers, manifest_layer)
        self.instructions = InstructionBundle(layers=layers, metadata=dict(self.instructions.metadata))

    # --- per-surface guidance and context builders ---

    def react_surface_instruction_layers(self, tool_names: set[str]) -> tuple[PromptLayer, ...]:
        """Tool-guidance layers for the react surface.

        Guidance is derived from the surface's actually-listed tool names
        (capability honesty: a ToolSelection that removes a tool removes its
        guidance with it — most importantly on read-only subagent runtimes).
        The enter_plan_mode guidance is only injected when the tool is
        registered. Skipped for caller-owned instruction bundles, matching
        runtime-owned instruction handling.
        """
        if not self.owns_instructions:
            return ()
        # sandboxed uses the same criterion as the environment instruction's
        # tool_mode line, so the env facts and the shell sandbox workarounds can
        # never disagree (never tooling.execution_sandboxed, whose
        # backend-availability check belongs to the approval review profile).
        sandboxed = self._options.effective_tool_mode() != "host"
        sources = list(first_party_tool_instruction_sources(tool_names, sandboxed=sandboxed))
        # Both flag AND listing: the flag gates registration, but a ToolSelection
        # can still deny the registered tool by name — its guidance must follow.
        if self._options.plan_mode_tool and ENTER_PLAN_MODE_TOOL in tool_names:
            sources.append(plan_mode_tool_instruction())
        return tuple(
            source.to_prompt_layer() for source in (*sources, *self.subagent_instruction_sources(tool_names=tool_names))
        )

    def subagent_instruction_sources(self, *, tool_names: set[str] | None = None) -> tuple[InstructionSource, ...]:
        # Guidance follows the actual listing, including caller tool selections.
        # Subagent runtimes have no spawn tool and never see this instruction.
        if self._options.subagent_executor is None:
            return ()
        if tool_names is not None and SUBAGENT_TOOL_NAME not in tool_names:
            return ()
        # Background bullets (parallel fan-out) follow the registry, not the
        # executor: a sync-only surface must not describe notifications it
        # cannot send. The austere://subagent/ re-read bullet follows the
        # output store instead — sync completions persist there too.
        return (
            subagent_tool_instruction(
                background=self.resources.subagent_registry is not None,
                persists=self.resources.subagent_output_store is not None,
            ),
        )

    def build_context_builders(self, tools: list[LLMToolSchema]) -> tuple[ContextBuilder, AdaptiveHistoryBuilder]:
        """Build the react surface's context builder for the given tool listing.

        Keep tool schemas stable across planning transitions: stage-specific
        operations validate their preconditions at invocation time.
        """
        options = self._options
        models = self._models
        counter = TiktokenCounter()
        if isinstance(options.prompt_profile, PromptProfile):
            main_profile = options.prompt_profile
        else:
            try:
                main_profile = _MAIN_PROFILE_FACTORIES[options.prompt_profile]()
            except KeyError:
                raise ValueError(
                    f"unknown prompt_profile {options.prompt_profile!r}; "
                    f"expected one of {sorted(_MAIN_PROFILE_FACTORIES)}"
                ) from None

        # usage 锚定校准:闭包在 build() 时读当前 run 的 steps(resume/clear/
        # rollback 整体换 run 后自动跟随)。compact 用量不参与锚点选择。
        model_source = models.model_source()
        slot = self._slot

        def anchor_provider() -> CalibrationAnchor | None:
            return latest_calibration_anchor(slot.run.state.steps, model_source=model_source)

        llm_context = AdaptiveHistoryBuilder(
            token_budget=models.token_budget,
            token_counter=counter,
            compact_threshold=models.compact_threshold,
            prompt_profile=main_profile,
            instruction_layers=(
                *self.instruction_layers,
                *self.react_surface_instruction_layers({tool.name for tool in tools}),
            ),
            tools=tools,
            anchor_provider=anchor_provider,
            model_source=model_source,
            discard_unknown_reasoning=models.discard_unknown_reasoning,
        )
        return llm_context, llm_context
