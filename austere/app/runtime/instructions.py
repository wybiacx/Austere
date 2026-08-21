"""指令/记忆/技能簇：InstructionBundle 解析、workspace 身份与 context builder 装配。

被 core 装配、持久化、回滚多方调用的最宽簇。`_runtime_owned_instructions`
所有权旗标的语义（调用方自带 bundle 绝不覆盖）在各函数内保持原样；
:func:`build_context_builders` 返回的 ``PlanModeSwitchBuilder`` 必须由调用方
以同一实例注册给 gate 与 llm（AGENTS.md 载荷契约），这里只构造一次。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import TYPE_CHECKING

from austere.core.context import CalibrationAnchor, TiktokenCounter, latest_calibration_anchor
from austere.core.context.builders.adaptive import AdaptiveHistoryBuilder
from austere.core.context.builders.base import ContextBuilder
from austere.core.context.builders.switch import PlanModeSwitchBuilder
from austere.core.instructions import (
    InstructionBundle,
    InstructionSource,
    resolve_instructions,
    runtime_instruction_sources,
)
from austere.core.orchestration.metadata import GraphMetadata
from austere.core.persistence import SavedRunRecord
from austere.core.prompts.model import PromptLayer, PromptProfile
from austere.core.prompts.profiles import compact_profile, explorer_profile, planner_profile, react_profile
from austere.core.runtime.plan import is_plan_active
from austere.core.skills import builtin_skills_root, skill_manifest_instruction
from austere.core.tools.assembly import (
    first_party_tool_instruction_sources,
)
from austere.core.tools.flow.planning_scope import planner_llm_tools
from austere.core.tools.implementations.plan_mode import (
    ENTER_PLAN_MODE_TOOL,
    PLAN_MODE_ONLY_TOOLS,
    exit_plan_mode_instruction,
    plan_mode_tool_instruction,
)
from austere.core.tools.implementations.subagent import SUBAGENT_TOOL_NAME, subagent_tool_instruction

if TYPE_CHECKING:
    from austere.app.runtime.core import AgentRuntimeV2


def refresh_runtime_instructions(rt: AgentRuntimeV2) -> None:
    """Re-resolve runtime instruction sources from the current host state.

    Runtime-owned instruction bundles are captured when a new run starts
    and stay stable across the run's ordinary turns (no per-turn refresh,
    keeping the system prompt prefix cache-friendly). ``load_run`` and
    ``rollback`` call this instead of restoring the snapshot's frozen
    bundle so the prompt always describes this process's actual execution
    environment — most importantly the effective tool mode and its
    sandbox/host guidance — rather than the environment the run was
    started under. It does not re-scan skill directories; that remains
    ``reload_skills``'s job.

    No-op when the instruction bundle was supplied by the caller
    (``instructions=...``): that bundle is caller-owned and must not be
    silently replaced with workspace-discovered layers."""

    if not rt._runtime_owned_instructions:
        return
    rt.instructions = resolve_runtime_instructions(rt)


def snapshot_runtime_instructions(rt: AgentRuntimeV2) -> InstructionBundle | None:
    if not rt._runtime_owned_instructions:
        return None
    return rt.instructions


def reload_skills(rt: AgentRuntimeV2) -> None:
    """Re-scan skill directories and refresh only the skill manifest layer.

    Refreshes the registry cache and the skill manifest so newly added or
    edited skills become visible to ``/skill``, the skill tool, and the LLM's
    ``Available Skills`` list. Project, environment, memory, and shared tool
    instruction layers are intentionally kept stable for the loaded run."""

    rt.skill_registry.reload()
    if not rt._runtime_owned_instructions or rt.instructions is None:
        return
    manifest = skill_manifest_instruction(rt.skill_registry.descriptors()) if rt.skills_enabled else None
    manifest_layer = manifest.to_prompt_layer() if manifest is not None else None
    layers = tuple(layer for layer in rt.instructions.layers if layer.name != "instructions.skills")
    if manifest_layer is not None:
        layers = (*layers, manifest_layer)
    rt.instructions = InstructionBundle(layers=layers, metadata=dict(rt.instructions.metadata))


def resolve_runtime_instructions(rt: AgentRuntimeV2) -> InstructionBundle:
    cwd = rt._instruction_cwd_path
    workspaces = instruction_workspaces(rt, cwd)
    sources = runtime_instruction_sources(
        cwd=cwd,
        llm_config=rt.llm_config,
        external_mcp_enabled=bool(rt.mcp_server_configs),
        tool_mode=rt._effective_tool_mode(),
        workspaces=workspaces,
        minimal_env=rt.minimal_env,
        env_allow=rt.env_allow,
        sandbox_writable=rt.sandbox_writable,
        execution_tools_enabled=rt._execution_tools_enabled(),
        memory_root=memory_root_path(rt) if rt.memory_enabled else None,
        current_project_memory_uri=(
            f"austere://memory/projects/{current_workspace_id(rt)}/" if rt.memory_enabled else None
        ),
        memory_initialization_error=rt._memory_initialization_error,
    )
    if rt.skills_enabled:
        manifest = skill_manifest_instruction(rt.skill_registry.descriptors())
        if manifest is not None:
            sources = (*sources, manifest)
    # Tool guidance is deliberately NOT part of this bundle: it follows each
    # surface's actually-listed tools and is appended per surface in
    # build_context_builders (the bundle resolves in __post_init__, before
    # the executor and its tool listing exist).
    return resolve_instructions(
        sources,
        metadata={"cwd": str(cwd), "workspaces": [str(path) for path in workspaces]},
    )


def instruction_workspaces(rt: AgentRuntimeV2, cwd: Path) -> list[Path]:
    if rt._workspace_roots:
        return list(rt._workspace_roots)
    return list(resolve_instruction_workspaces(rt, cwd))


def resolve_instruction_workspaces(rt: AgentRuntimeV2, cwd: Path) -> tuple[Path, ...]:
    if rt.mcp_workspace:
        workspaces = tuple(Path(path).expanduser().resolve(strict=False) for path in rt.mcp_workspace)
    else:
        workspaces = (cwd.expanduser().resolve(strict=False),)
    return workspaces or (cwd.expanduser().resolve(strict=False),)


def memory_root_path(rt: AgentRuntimeV2) -> Path:
    if rt.memory_root is not None:
        return Path(rt.memory_root).expanduser().resolve(strict=False)
    return (Path.home() / ".austere" / "memory").resolve(strict=False)


def skills_root_path() -> Path:
    return (Path.home() / ".austere" / "skills").resolve(strict=False)


def current_workspace_id(rt: AgentRuntimeV2) -> str:
    return rt._current_project_memory_id


def derive_project_memory_id(workspace: Path) -> str:
    identity = project_identity_path(workspace)
    return hashlib.sha256(str(identity).encode("utf-8")).hexdigest()[:16]


def project_identity_path(workspace: Path) -> Path:
    resolved = workspace.expanduser().resolve(strict=False)
    for candidate in (resolved, *resolved.parents):
        if (candidate / ".git").exists():
            return candidate.resolve(strict=False)
    return resolved


def bootstrap_memory_store(rt: AgentRuntimeV2) -> None:
    root = memory_root_path(rt)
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
        rt._memory_initialization_error = None
    except OSError as exc:
        rt._memory_initialization_error = exc.__class__.__name__


def write_memory_index_if_missing(path: Path, content: str) -> None:
    if path.exists():
        return
    path.write_text(content, encoding="utf-8")


def filesystem_readonly_roots(rt: AgentRuntimeV2) -> list[str]:
    # Skill roots sit outside the workspace (built-in ships in the package,
    # global lives under ~/.austere/skills), so expose them read-only here
    # to let read_file load a skill's bundled files. Project skills already
    # live inside the workspace, so they are not (and must not be) added —
    # that would make them unwritable.
    roots = [str(builtin_skills_root()), str(skills_root_path())]
    if rt.tool_output_store is not None:
        roots.append(str(rt.tool_output_store.output_dir(rt.run.id)))
    # The plan file is readable by real path but writable only through the
    # plan-mode tools — write_file/update_file at the bare path is refused
    # here, matching the read-only austere://plans/ resource handler.
    roots.append(str(rt.plan_file_store.plan_dir(rt.run.id)))
    # Same deal for subagent answers: the explore tool's completion paths
    # (background registry finish + sync return) are the only writers,
    # matching the read-only austere://subagent/ handler.
    roots.append(str(rt.subagent_output_store.output_dir(rt.run.id)))
    return roots


def snapshot_metadata(rt: AgentRuntimeV2) -> GraphMetadata:
    cwd = rt._instruction_cwd_path
    workspaces = instruction_workspaces(rt, cwd)
    return GraphMetadata(
        cwd=str(cwd.resolve(strict=False)),
        workspaces=tuple(str(path.resolve(strict=False)) for path in workspaces),
        tool_mode=rt._effective_tool_mode(),
    )


def current_workspace_keys(rt: AgentRuntimeV2) -> list[str]:
    metadata = snapshot_metadata(rt)
    if metadata.workspaces:
        return [normalize_workspace_key(path) for path in metadata.workspaces]
    return [normalize_workspace_key(metadata.cwd)]


def record_matches_current_workspace(rt: AgentRuntimeV2, record: SavedRunRecord) -> bool:
    current_workspaces = set(current_workspace_keys(rt))
    record_workspaces = record.workspaces or ((record.workspace,) if record.workspace else ())
    return any(normalize_workspace_key(workspace) in current_workspaces for workspace in record_workspaces)


def normalize_workspace_key(path: str) -> str:
    return str(Path(path).expanduser().resolve(strict=False))


def react_surface_instruction_layers(rt: AgentRuntimeV2, tool_names: set[str]) -> tuple[PromptLayer, ...]:
    """Tool-guidance layers for the react surface.

    Guidance is derived from the surface's actually-listed tool names
    (capability honesty: a ToolSelection that removes a tool removes its
    guidance with it — most importantly on read-only subagent runtimes).
    The enter_plan_mode guidance is only injected when the tool is
    registered. Skipped for caller-owned instruction bundles, matching
    runtime-owned instruction handling.
    """
    if not rt._runtime_owned_instructions:
        return ()
    # sandboxed uses the same criterion as the environment instruction's
    # tool_mode line, so the env facts and the shell sandbox workarounds can
    # never disagree (never assembly.execution_sandboxed, whose
    # backend-availability check belongs to the approval review profile).
    sources = list(first_party_tool_instruction_sources(tool_names, sandboxed=rt._effective_tool_mode() != "host"))
    # Both flag AND listing: the flag gates registration, but a ToolSelection
    # can still deny the registered tool by name — its guidance must follow.
    if rt.plan_mode_tool and ENTER_PLAN_MODE_TOOL in tool_names:
        sources.append(plan_mode_tool_instruction())
    return tuple(
        source.to_prompt_layer() for source in (*sources, *subagent_instruction_sources(rt, tool_names=tool_names))
    )


def plan_mode_instruction_layers(rt: AgentRuntimeV2, tool_names: set[str]) -> tuple[PromptLayer, ...]:
    """Tool-guidance layers for the plan-mode surface.

    Same derivation as the react surface — the planner's narrower tool list
    yields read/git/ask guidance only — plus the exit_plan_mode contract.
    Skipped for caller-owned instruction bundles."""
    if not rt._runtime_owned_instructions:
        return ()
    sources = (
        *first_party_tool_instruction_sources(tool_names),
        exit_plan_mode_instruction(),
        *subagent_instruction_sources(rt, planner=True, tool_names=tool_names),
    )
    return tuple(source.to_prompt_layer() for source in sources)


def subagent_instruction_sources(
    rt: AgentRuntimeV2, *, planner: bool = False, tool_names: set[str] | None = None
) -> tuple[InstructionSource, ...]:
    # The explore tool is available in BOTH react and plan mode (read-only,
    # planner-listable), so unlike the react-only sources above its
    # guidance is appended to both surfaces — always conditional on the
    # tool actually being registered (capability honesty: a subagent's own
    # runtime has no spawn tool and never sees this). When the caller knows
    # the surface's listed tool names, the guidance additionally follows the
    # listing: a ToolSelection denying `explore` by name takes it with it.
    if rt.subagent_executor is None:
        return ()
    if tool_names is not None and SUBAGENT_TOOL_NAME not in tool_names:
        return ()
    # Background bullets (parallel fan-out) follow the registry, not the
    # executor: a sync-only surface must not describe notifications it
    # cannot send. The austere://subagent/ re-read bullet follows the
    # output store instead — sync completions persist there too. The
    # planner variant additionally omits the subagent_kill sentence — that
    # tool is planner-unlisted, and guidance must not point at it there.
    return (
        subagent_tool_instruction(
            background=rt.subagent_registry is not None,
            planner=planner,
            persists=rt.subagent_output_store is not None,
        ),
    )


# Resident profile factories for the main (non-plan) surface, selected by
# AgentRuntimeV2.prompt_profile when it is a name; a PromptProfile object (a
# custom user persona) is used directly, never through this table. Plan/compact
# contexts are built the same regardless: plan mode is a switch within a
# session, and the compactor is a generic transcript compressor.
_MAIN_PROFILE_FACTORIES = {
    "react": react_profile,
    "explorer": explorer_profile,
}


def build_context_builders(rt: AgentRuntimeV2) -> tuple[ContextBuilder, AdaptiveHistoryBuilder]:
    counter = TiktokenCounter()
    if isinstance(rt.prompt_profile, PromptProfile):
        main_profile = rt.prompt_profile
    else:
        try:
            main_profile = _MAIN_PROFILE_FACTORIES[rt.prompt_profile]()
        except KeyError:
            raise ValueError(
                f"unknown prompt_profile {rt.prompt_profile!r}; expected one of {sorted(_MAIN_PROFILE_FACTORIES)}"
            ) from None
    # The plan-mode-only tools (write_plan/update_plan/exit_plan_mode) are
    # registered with the provider (plan mode must always have its drafting
    # surface and its exit) but only the plan-mode surface may list them.
    react_tools = [tool for tool in rt.executor.llm_tools() if tool.name not in PLAN_MODE_ONLY_TOOLS]
    plan_tools = planner_llm_tools(rt.executor.provider)

    # usage 锚定校准:闭包在 build() 时读当前 run 的 steps(resume/clear/
    # rollback 整体换 run 后自动跟随)。plan/react 两面共享同一 ratio——历史
    # step 无面标记,前缀差异有界且 provider tokenizer 偏差与面无关;compact
    # builder 不锚定(flat transcript 口径不同,其估算也无路由消费者)。
    def anchor_provider() -> CalibrationAnchor | None:
        return latest_calibration_anchor(rt.run.state.steps)

    react_context = AdaptiveHistoryBuilder(
        token_budget=rt.token_budget,
        token_counter=counter,
        compact_threshold=rt.compact_threshold,
        prompt_profile=main_profile,
        instruction_layers=(
            *rt.instruction_layers,
            *react_surface_instruction_layers(rt, {tool.name for tool in react_tools}),
        ),
        tools=react_tools,
        anchor_provider=anchor_provider,
    )
    plan_context = AdaptiveHistoryBuilder(
        token_budget=rt.token_budget,
        token_counter=counter,
        compact_threshold=rt.compact_threshold,
        prompt_profile=planner_profile(),
        instruction_layers=(
            *rt.instruction_layers,
            *plan_mode_instruction_layers(rt, {tool.name for tool in plan_tools}),
        ),
        tools=plan_tools,
        anchor_provider=anchor_provider,
    )
    llm_context = PlanModeSwitchBuilder(
        lambda: is_plan_active(rt.run.state),
        plan=plan_context,
        react=react_context,
    )
    compact_context = AdaptiveHistoryBuilder(
        token_budget=rt.token_budget,
        token_counter=counter,
        compact_threshold=rt.compact_threshold,
        prompt_profile=compact_profile(),
    )
    return llm_context, compact_context
