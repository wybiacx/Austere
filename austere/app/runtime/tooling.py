"""Second assembly stage: the tool provider and executor built by start().

Six of the seven callbacks handed to the provider and executor read the run
through the RunSlot at call time, so load/clear/rollback keep them pointed
at the current run — a load-bearing resume invariant, never capture eagerly.
The one exemption is ``display_path_mapper``: it binds the resource
resolver's method, which is safe because the resolver is never replaced and
reads the run id through its own call-time closure.
"""

from __future__ import annotations

import inspect
import logging
import os
from collections.abc import Callable, Sequence
from pathlib import Path

from austere.app.runtime.models import ModelService
from austere.app.runtime.options import RuntimeOptions
from austere.app.runtime.state import RunSlot, RuntimeResources
from austere.core.tools.assembly.first_party import FirstPartyToolConfig, build_first_party_provider
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.provider import ToolProvider, closable_provider
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.implementations.plan_mode import PLAN_MODE_ONLY_TOOLS
from austere.core.tools.implementations.shell.bash_prefix_approval import derive_bash_approval_pattern
from austere.core.tools.implementations.web.query import DEFAULT_WEB_FETCH_TIMEOUT, WebFetchService
from austere.core.tools.providers import FilteredToolProvider, MCPServerConfig, build_mcp_provider
from austere.core.tools.providers.composite import CompositeToolProvider

logger = logging.getLogger(__name__)


def execution_sandboxed(tool_mode: str) -> bool:
    """Whether first-party shell commands actually run inside the OS sandbox.

    Requires BOTH sandbox tool-mode and an available backend — never trust
    the mode alone, so a "mode says sandbox but no backend" host can never
    get the permissive sandbox review profile without real confinement.
    Reaching here means the execution provider already constructed (POSIX,
    fail-closed), so the lazy posix import is safe.
    """
    if tool_mode != "sandbox":
        return False
    from austere.core.tools.implementations.shell.posix import sandbox_backend_available

    return sandbox_backend_available()


class ToolingService:
    def __init__(
        self,
        options: RuntimeOptions,
        slot: RunSlot,
        resources: RuntimeResources,
        models: ModelService,
        *,
        workspace_dirs: Callable[[], Sequence[Path]],
        workspace_roots: Callable[[], Sequence[Path]],
        readonly_roots: Callable[[], list[str]],
        active_checkpoint_id: Callable[[], str],
    ) -> None:
        self._options = options
        self._slot = slot
        self._resources = resources
        self._models = models
        self._workspace_dirs = workspace_dirs
        self._workspace_roots = workspace_roots
        self._readonly_roots = readonly_roots
        self._active_checkpoint_id = active_checkpoint_id
        self.provider: ToolProvider | None = None
        self.executor: ToolExecutor | None = None
        self.approval_callback: object = None
        self.active_mcp_configs: list[MCPServerConfig] = []

    async def start(self, approval_callback, user_question_callback=None) -> None:
        options = self._options
        resources = self._resources
        models = self._models
        slot = self._slot
        self.approval_callback = approval_callback
        await models.start_client()
        tool_mode = options.effective_tool_mode()
        first_party = build_first_party_provider(
            FirstPartyToolConfig(
                web_fetch_service=WebFetchService(
                    store=resources.web_page_store,
                    llm_factory=models.create_web_reader_llm,
                    current_run_id=lambda: slot.run.id,
                    timeout_seconds=options.web_fetch_timeout or DEFAULT_WEB_FETCH_TIMEOUT,
                    retry_delays=lambda: models.retry_delays,
                ),
                web_search_config=options.web_search_config,
                tool_mode=tool_mode,
                workspace=[str(path) for path in self._workspace_dirs()],
                minimal_env=options.minimal_env,
                env_allow=options.env_allow,
                sandbox_writable=options.sandbox_writable,
                readonly_roots_provider=self._readonly_roots,
                resource_resolver=resources.resource_resolver,
                # None keeps the skill tool structurally unregistered (the main
                # gate); the manifest layer follows the same flag in the
                # instruction resolution and skill reload.
                skill_registry=resources.skill_registry if options.skills_enabled else None,
                task_state_provider=lambda: slot.run.state.data,
                reminder_registry=resources.reminder_registry,
                plan_state_provider=(lambda: slot.run.state.data) if options.prompt_profile != "explorer" else None,
                plan_file_store=resources.plan_file_store,
                current_run_id=lambda: slot.run.id,
                enter_plan_mode_enabled=options.plan_mode_tool,
                subagent_executor=options.subagent_executor,
                subagent_registry=resources.subagent_registry,
                subagent_output_store=resources.subagent_output_store,
                git_tools_enabled=(options.prompt_profile == "explorer"),
                git_confine_to_workspace=options.git_confine_to_workspace,
                vision_capability=models.vision_enabled if options.tool_vision else None,
            )
        )
        providers: list[ToolProvider] = [first_party]
        try:
            self.active_mcp_configs = []
            if options.mcp_server_configs:
                self.active_mcp_configs = list(options.mcp_server_configs)
                providers.append(
                    await build_mcp_provider(options.mcp_server_configs, stderr_log=options.mcp_stderr_log)
                )
            # Application-registered tools come last: a name clash with a
            # first-party or MCP tool fails assembly in the composite below.
            providers.extend(options.extra_tool_providers)
            provider: ToolProvider = CompositeToolProvider(providers)
            # Restrict the tool surface at the listing layer so filtered tools never
            # reach the LLM. The wrapper owns lifecycle (delegates close), so MCP
            # subprocesses are still torn down via the provider's close.
            if options.tool_selection is not None and not options.tool_selection.is_empty():
                provider = FilteredToolProvider(
                    provider,
                    options.tool_selection,
                    # Plan mode must always keep its drafting surface and its
                    # model-usable exit: a selection that filtered write_plan or
                    # exit_plan_mode out would strand an entered plan mode (denied
                    # at both listing and invoke). These schemas stay resident;
                    # inactive-stage calls are denied before approval. Explorer
                    # runtimes never register these tools in the first place.
                    exempt_names=PLAN_MODE_ONLY_TOOLS,
                )
            sandboxed = execution_sandboxed(tool_mode)
            models.safety_reviewer = models.build_safety_reviewer(
                self._workspace_roots(),
                # Extra writable roots only exist inside a real sandbox. The
                # toolset already rejected invalid entries at construction;
                # render them with the same expanduser+realpath spelling the
                # sandbox actually grants.
                extra_writable_roots=(
                    [os.path.realpath(os.path.expanduser(p)) for p in options.sandbox_writable or ()]
                    if sandboxed
                    else ()
                ),
            )
            executor = ToolExecutor(
                provider,
                policy=options.policy,
                approval_callback=approval_callback,
                user_question_callback=user_question_callback,
                journal=resources.tool_journal,
                mutation_recorder=resources.run_store,
                checkpoint_id_provider=self._active_checkpoint_id,
                output_store=resources.tool_output_store,
                display_path_mapper=resources.resource_resolver.display_uri_for_path,
                safety_reviewer=models.safety_reviewer,
                execution_sandboxed=sandboxed,
                plan_state_provider=lambda: slot.run.state,
            )
        except BaseException:
            # Until assembly commits, this task owns every acquired provider:
            # close them here, in reverse order. A secondary cleanup error must
            # not replace the startup error or prevent cleanup of earlier providers.
            for acquired in reversed(providers):
                try:
                    closable = closable_provider(acquired)
                    if closable is not None:
                        result = closable.close()
                        if inspect.isawaitable(result):
                            await result
                except BaseException:
                    logger.warning("Failed to close a tool provider after runtime startup failure")
            raise
        # Transfer ownership only after construction succeeds, without an await.
        self.provider = provider
        self.executor = executor

    def remember_bash_approval_prefix(self, invocation: ToolInvocation) -> str:
        pattern = derive_bash_approval_pattern(invocation.arguments)
        store = self._resources.bash_approval_prefix_store
        saved = store.add(pattern)
        store.install_into_policy(self._options.policy)
        return saved

    async def close(self) -> None:
        resources = self._resources
        if resources.reminder_registry is not None:
            resources.reminder_registry.close()
        # Subagent tasks first, while the loop is fully healthy: each cancel
        # propagates into a sub-run whose own close() needs the loop.
        if resources.subagent_registry is not None:
            await resources.subagent_registry.aclose()
        await self._models.close_auxiliary()
        close_provider = getattr(self.provider, "close", None)
        try:
            if close_provider is not None:
                result = close_provider()
                if inspect.isawaitable(result):
                    await result
        finally:
            await self._models.close_client()
