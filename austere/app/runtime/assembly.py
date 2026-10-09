"""装配簇：start/close 的第二段装配（LLM、tool provider、executor）。

``__post_init__``（stores/registry/instructions 的第一段装配）留在 core.py。
``start`` 交给 provider/executor 的 7 个回调里 6 个在调用时经 ``rt``
取值（bound delegator 或闭包），load/clear/rollback 换 run 后语义不变——
这是 resume 正确性的载荷契约，不能改成急切捕获。唯一豁免是
``display_path_mapper``：它急切绑定 ``rt.resource_resolver`` 的方法，安全
在于 resolver 在 ``__post_init__`` 创建后从不换实例，run id 由 resolver
内部自己的闭包在调用时取值。
"""

from __future__ import annotations

import inspect
import logging
from copy import deepcopy
from typing import TYPE_CHECKING

from austere.app.runtime import instructions as instructions_mod
from austere.core.context.compaction import validate_compaction_budget
from austere.core.llm import LLMFactory, SingleModelRouter
from austere.core.tools.assembly.first_party import FirstPartyToolConfig, build_first_party_provider
from austere.core.tools.contracts.provider import ToolProvider, closable_provider
from austere.core.tools.flow.execution_context import get_tool_execution_context
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.safety_review import (
    DEFAULT_SAFETY_REVIEW_TIMEOUT_SECONDS,
    CommandSafetyReviewer,
)
from austere.core.tools.implementations.plan_mode import PLAN_MODE_ONLY_TOOLS
from austere.core.tools.implementations.web.query import DEFAULT_WEB_FETCH_TIMEOUT, WebFetchService
from austere.core.tools.providers import FilteredToolProvider, build_mcp_provider
from austere.core.tools.providers.composite import CompositeToolProvider

if TYPE_CHECKING:
    from austere.app.runtime.core import AgentRuntimeV2

logger = logging.getLogger(__name__)


async def start(rt: AgentRuntimeV2, approval_callback, user_question_callback=None) -> None:
    rt.approval_callback = approval_callback
    rt._llm = create_llm(rt)
    try:
        apply_llm_context_window(rt)
    except ValueError:
        if not await close_llm_client(rt._llm):
            rt._retired_llms.append(rt._llm)
        rt._llm = None
        raise
    rt.model_router = SingleModelRouter(rt._llm)
    tool_mode = rt._effective_tool_mode()
    cwd = rt._instruction_cwd_path
    first_party = build_first_party_provider(
        FirstPartyToolConfig(
            web_fetch_service=WebFetchService(
                store=rt.web_page_store,
                llm_factory=lambda: create_web_reader_llm(rt),
                current_run_id=lambda: rt.run.id,
                timeout_seconds=rt.web_fetch_timeout or DEFAULT_WEB_FETCH_TIMEOUT,
                retry_delays=lambda: rt.retry_delays,
            ),
            tool_mode=tool_mode,
            workspace=[str(path) for path in instructions_mod.instruction_workspaces(rt, cwd)],
            minimal_env=rt.minimal_env,
            env_allow=rt.env_allow,
            sandbox_writable=rt.sandbox_writable,
            readonly_roots_provider=rt._filesystem_readonly_roots,
            resource_resolver=rt.resource_resolver,
            # None keeps the skill tool structurally unregistered (the main
            # gate); the manifest layer follows the same flag in
            # resolve_runtime_instructions / reload_skills.
            skill_registry=rt.skill_registry if rt.skills_enabled else None,
            task_state_provider=lambda: rt.run.state.data,
            reminder_registry=rt.reminder_registry,
            plan_state_provider=(lambda: rt.run.state.data) if rt.prompt_profile != "explorer" else None,
            plan_file_store=rt.plan_file_store,
            current_run_id=lambda: rt.run.id,
            enter_plan_mode_enabled=rt.plan_mode_tool,
            subagent_executor=rt.subagent_executor,
            subagent_registry=rt.subagent_registry,
            subagent_output_store=rt.subagent_output_store,
            git_tools_enabled=(rt.prompt_profile == "explorer"),
            git_confine_to_workspace=rt.git_confine_to_workspace,
            vision_capability=rt._model_vision_enabled if rt.tool_vision else None,
        )
    )
    providers: list[ToolProvider] = [first_party]
    try:
        rt._active_configs = []
        if rt.mcp_server_configs:
            rt._active_configs = list(rt.mcp_server_configs)
            providers.append(await build_mcp_provider(rt.mcp_server_configs))
        provider: ToolProvider = CompositeToolProvider(providers)
        # Restrict the tool surface at the listing layer so filtered tools never
        # reach the LLM. The wrapper owns lifecycle (delegates close), so MCP
        # subprocesses are still torn down via getattr(rt.provider, "close").
        if rt.tool_selection is not None and not rt.tool_selection.is_empty():
            provider = FilteredToolProvider(
                provider,
                rt.tool_selection,
                # Plan mode must always keep its drafting surface and its
                # model-usable exit: a selection that filtered write_plan or
                # exit_plan_mode out would strand an entered plan mode (denied
                # at both listing and invoke). These schemas stay resident;
                # inactive-stage calls are denied before approval. Explorer
                # runtimes never register these tools in the first place.
                exempt_names=PLAN_MODE_ONLY_TOOLS,
            )
        rt._safety_reviewer = rt._build_safety_reviewer()
        executor = ToolExecutor(
            provider,
            policy=rt.policy,
            approval_callback=approval_callback,
            user_question_callback=user_question_callback,
            journal=rt.tool_journal,
            mutation_recorder=rt.run_store,
            checkpoint_id_provider=rt.active_checkpoint_id,
            output_store=rt.tool_output_store,
            display_path_mapper=rt.resource_resolver.display_uri_for_path,
            safety_reviewer=rt._safety_reviewer,
            execution_sandboxed=execution_sandboxed(tool_mode),
            plan_state_provider=lambda: rt.run.state,
        )
    except BaseException:
        # Until assembly commits, this task owns every acquired provider.
        # MCP retains AnyIO scopes: close here, in reverse order, never in a
        # new task/shield. A secondary cleanup error must not replace the
        # startup error or prevent cleanup of earlier providers.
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
    rt.provider = provider
    rt.executor = executor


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


def create_web_reader_llm(rt: AgentRuntimeV2):
    source = rt.web_fetch_llm_config
    resolved = source() if callable(source) else source
    config = deepcopy(rt.llm_config if resolved is None else resolved)
    context = get_tool_execution_context()
    run_id = context.run_id if context is not None else rt.run.id
    if config.get("provider") == "openai_responses" or config.get("openrouter_session"):
        config["current_run_id"] = lambda: f"{run_id}:web"
    return LLMFactory.create_llm(**config)


def build_safety_reviewer(rt: AgentRuntimeV2) -> CommandSafetyReviewer:
    # Lazy factory: config resolution AND client construction both happen
    # on the first command review, so a missing reviewer API key (or any
    # resolve error) surfaces there as `unavailable` — never as a startup
    # failure for sessions that never trigger a review. The
    # fallback builds a second client from the main llm_config instead of
    # sharing rt._llm, so a review can never interleave with an in-flight
    # session stream.
    def _create_reviewer_llm() -> object:
        source = rt.safety_review_llm_config
        config = source() if callable(source) else source
        return LLMFactory.create_llm(**dict(config or llm_config_for_create(rt)))

    return CommandSafetyReviewer(
        llm_factory=_create_reviewer_llm,
        timeout_seconds=rt.safety_review_timeout or DEFAULT_SAFETY_REVIEW_TIMEOUT_SECONDS,
        # Trusted scope context for the review prompt: lets the reviewer
        # judge in-workspace vs out-of-workspace reads.
        workspace_roots=[str(path) for path in rt._workspace_roots],
    )


async def close_llm_client(llm: object) -> bool:
    close_client = getattr(llm, "close", None)
    if close_client is None:
        return True
    try:
        result = close_client()
        if inspect.isawaitable(result):
            await result
    except Exception:
        # SDK exception text can contain connection/authentication data.
        return False
    return True


async def close(rt: AgentRuntimeV2) -> None:
    if rt.reminder_registry is not None:
        rt.reminder_registry.close()
    # Subagent tasks first, while the loop is fully healthy: each cancel
    # propagates into a sub-run whose own close() needs the loop.
    if rt.subagent_registry is not None:
        await rt.subagent_registry.aclose()
    if rt._safety_reviewer is not None:
        await rt._safety_reviewer.close()
    for retired in tuple(rt._retired_llms):
        if await close_llm_client(retired):
            rt._retired_llms.remove(retired)
    llm_close = getattr(rt._llm, "close", None)
    close_provider = getattr(rt.provider, "close", None)
    if close_provider is None:
        if llm_close is not None:
            result = llm_close()
            if inspect.isawaitable(result):
                await result
        return

    try:
        result = close_provider()
        if inspect.isawaitable(result):
            await result
    finally:
        if llm_close is not None:
            result = llm_close()
            if inspect.isawaitable(result):
                await result


def create_llm(rt: AgentRuntimeV2) -> object:
    return LLMFactory.create_llm(**llm_config_for_create(rt))


def llm_config_for_create(rt: AgentRuntimeV2, llm_config: dict | None = None) -> dict:
    config = dict(rt.llm_config if llm_config is None else llm_config)
    if config.get("provider") == "openrouter" and config.get("openrouter_session"):
        config["current_run_id"] = lambda: rt.run.id
    if config.get("provider") == "openai_responses":
        config["current_run_id"] = lambda: rt.run.id
    return config


def apply_llm_context_window(rt: AgentRuntimeV2) -> None:
    capabilities = getattr(rt._llm, "capabilities", None)
    context_window = getattr(capabilities, "context_window", None)
    try:
        limit = int(context_window)
    except (TypeError, ValueError):
        limit = 0
    budget = min(rt.token_budget, limit) if limit > 0 else rt.token_budget
    validate_compaction_budget(budget)
    rt.token_budget = budget
