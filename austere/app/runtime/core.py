"""austere.core ReAct runtime装配for the REPL."""

from __future__ import annotations

import hashlib
import inspect
import json
import logging
import os
import re
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

from austere.app.attachments import AttachmentInput, ingest_user_attachments
from austere.core.context import (
    ReminderDisplayEvent,
    RuntimeReminder,
    RuntimeReminderProvider,
    TiktokenCounter,
    ToolReminderProvider,
    append_split_reminders,
    collect_runtime_reminders,
    collect_tool_reminders,
    defuse_reminder_tags,
    runtime_reminder_message,
    sanitize_reminder_value,
)
from austere.core.context.builders.adaptive import AdaptiveHistoryBuilder
from austere.core.context.builders.base import ContextBuilder
from austere.core.context.builders.switch import PlanModeSwitchBuilder
from austere.core.context.eviction import (
    EvictionRecord,
    apply_evictions,
    propose_eviction,
    stub_token_saving,
)
from austere.core.context.history_metadata import HistoryMetadata, plan_internal_metadata
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.instructions import (
    InstructionBundle,
    InstructionSource,
    resolve_instructions,
    runtime_instruction_sources,
)
from austere.core.llm import LLMFactory, ModelRouter, SingleModelRouter
from austere.core.llm.messages import llm_message_text
from austere.core.orchestration.nodes.context_gate_node import COMPACT_COMPLETED_KEY
from austere.core.persistence import (
    GraphMetadata,
    IncrementalRunStore,
    PlanFileStore,
    RunCheckpoint,
    RunCheckpointRecord,
    RunSnapshot,
    RunStore,
    SavedRunRecord,
    SQLiteRunStore,
    SQLiteToolInvocationJournal,
    SubagentOutputStore,
    ToolOutputStore,
    plan_uri,
    restore_run,
    snapshot_run,
    subagent_uri,
)
from austere.core.prompts.model import PromptLayer
from austere.core.prompts.profiles import compact_profile, planner_profile, react_profile
from austere.core.resources import AustereResourceResolver
from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.human import (
    clear_human_state,
    is_awaiting_human,
    is_waiting_for_human,
    mark_awaiting_human,
    mark_human_input_ready,
)
from austere.core.runtime.interrupts import InterruptStateKey
from austere.core.runtime.plan import (
    activate_plan_mode,
    clear_plan_entry_used,
    deactivate_plan_mode,
    is_plan_active,
    mark_plan_entry_used,
    normalize_plan_state,
    plan_entry_used,
)
from austere.core.runtime.rollback import RollbackPreview, RollbackResult, apply_rollback, build_rollback_preview
from austere.core.runtime.run import Run
from austere.core.runtime.tool_recovery import RECOVERED_TOOL_STOP_AFTER_BATCH_KEY
from austere.core.skills import SkillRegistry, builtin_skills_root, skill_manifest_instruction
from austere.core.tools.assembly import (
    react_execution_tool_instruction_sources,
    shared_first_party_tool_instruction_sources,
)
from austere.core.tools.assembly.first_party import FirstPartyToolConfig, build_first_party_provider
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.observation import ToolObservation, ToolRecovery
from austere.core.tools.contracts.provider import ToolProvider
from austere.core.tools.contracts.result import (
    FilesystemEffectKind,
    ToolResult,
    ToolTermination,
    ToolTerminationKind,
)
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.journal import (
    NullToolInvocationJournal,
    ToolInvocationJournal,
    ToolInvocationRecord,
    ToolInvocationStatus,
)
from austere.core.tools.flow.planning_scope import planner_llm_tools
from austere.core.tools.flow.policy import PolicyDecision, PolicySet, build_default_tool_policy
from austere.core.tools.flow.safety_review import (
    DEFAULT_SAFETY_REVIEW_TIMEOUT_SECONDS,
    CommandSafetyReviewer,
)
from austere.core.tools.implementations.plan_mode import (
    ENTER_PLAN_MODE_TOOL,
    EXIT_PLAN_MODE_TOOL,
    PLAN_MODE_ONLY_TOOLS,
    exit_plan_mode_instruction,
    plan_mode_tool_instruction,
)
from austere.core.tools.implementations.shell import background as shell_background
from austere.core.tools.implementations.shell.bash_prefix_approval import (
    BashApprovalPrefixStore,
    derive_bash_approval_pattern,
)
from austere.core.tools.implementations.subagent import (
    SUBAGENT_KILL_TOOL_NAME,
    SUBAGENT_TOOL_NAME,
    SubagentExecutor,
    SubagentTaskCompletion,
    SubagentTaskRegistry,
    outcome_cost_metadata,
    outcome_to_text,
    subagent_tool_instruction,
)
from austere.core.tools.implementations.tasks.provider import TASK_STATE_KEY
from austere.core.tools.providers import (
    FilteredToolProvider,
    MCPServerConfig,
    RiskLevel,
    ToolSelection,
    build_mcp_provider,
)
from austere.core.tools.providers.composite import CompositeToolProvider

logger = logging.getLogger(__name__)
_DEFAULT_CANCEL_REASON = "interrupted before execution"
# Only ever produced by _task_reminders; the dedup scan uses it to identify
# which reminder message carries the most recent task snapshot.
_TASK_SNAPSHOT_HEADER = "Current task list (background state, not a user request):"

# Node ids of the removed plan-review subgraph. Legacy snapshots paused inside
# it have no node to resume in the collapsed graph; loading them degrades to
# not-resumable instead of crashing the engine on an unknown node.
REMOVED_PLAN_NODES = frozenset({"plan_enter", "plan_draft", "plan_tools", "plan_review"})

RESUME_GRAPH_KEY = "resume_graph"
_LEGACY_ACTIVE_GRAPH_KEY = "active_graph"
MANUAL_COMPACT_GRAPH = "manual_compact"

# Subagent completion reminder shaping: answers at or under the inline cap
# ride the reminder whole; longer ones ship a head preview plus the
# austere://subagent/ URI.
_SUBAGENT_INLINE_MAX_CHARS = 2048
_SUBAGENT_SUMMARY_LINES = 15

# Resolution markers for the resume-time lost-subagent scan: completion
# reminders, kill results, and the lost notice itself each carry one stable
# text marker; wording is contract, locked by tests. Spawns are NOT text —
# they are identified structurally via ``ToolResult.data["subagent_background"]``
# (persisted by the codec), because a sync explore's answer body is arbitrary
# subagent prose that may quote the spawn line verbatim.
_SUBAGENT_RESOLVED_RES = (
    re.compile(r"subagent task '([0-9a-f]{12})'[^\n]*finished"),
    re.compile(r"\[killed subagent task '([0-9a-f]{12})'\]"),
    re.compile(r"subagent task '([0-9a-f]{12})' was lost"),
)


@dataclass(frozen=True)
class ManualCompactTier:
    """手动 /compact 第一级(工具结果淘汰)的战果与分级判定。"""

    record: EvictionRecord | None  # None = 无合格候选
    skip_llm: bool  # 淘汰后已在 trigger 之内,LLM 压缩可跳过
    # 淘汰后 llm 投影的估算 token 数。skip 路径不产生 context step,
    # /stats 要到下一轮才刷新,战果文案里直接带上这个数。
    context_tokens: int = 0
_PRE_START_TOOL_STATUSES = frozenset(
    {
        ToolInvocationStatus.PLANNED,
        ToolInvocationStatus.POLICY_DECIDED,
        ToolInvocationStatus.APPROVAL_REQUIRED,
        ToolInvocationStatus.APPROVED,
    }
)


@dataclass
class AgentRuntimeV2:
    llm_config: dict
    tool_mode: str = "host"
    mcp_mode: str | None = None
    mcp_workspace: list[str] | None = None
    max_auto_steps: int | None = None
    token_budget: int = 200000
    # Matches app.config.DEFAULT_COMPACT_THRESHOLD (the CLI always resolves and
    # passes an explicit value; this default covers direct embedding).
    compact_threshold: float = 0.9
    force_compact: bool = False
    minimal_env: bool = False
    env_allow: list[str] = field(default_factory=list)
    # Extra sandbox-writable roots for the shell sandbox (sandbox tool-mode
    # only; validated fail-closed at execution-tool configure time).
    sandbox_writable: list[str] = field(default_factory=list)
    mcp_server_configs: list[MCPServerConfig] | None = None
    # Optional subset of the assembled tool surface. When set, the LLM only sees
    # the surviving tools (see FilteredToolProvider). None = full tool set.
    tool_selection: ToolSelection | None = None
    # Register the enter_plan_mode tool so the agent can enter plan mode on
    # its own. Gates only agent-initiated entry: exit_plan_mode is always
    # registered so an entered plan mode always has an exit. Headless assembly
    # disables entry by default — with no approval callback exit_plan_mode is
    # never approved under manual/auto_edits, so an unattended run
    # entering plan mode would stall instead of finishing its work. (An
    # explicit approval="auto" auto-approves before the callback, executing
    # the plan unreviewed — the configured full-auto semantics.)
    plan_mode_tool: bool = True
    instructions: InstructionBundle | None = None
    instruction_cwd: str | Path | None = None
    autosave: bool = False
    run_store_path: str | Path = field(default_factory=lambda: Path.home() / ".austere")
    memory_enabled: bool = True
    memory_root: str | Path | None = None
    run_store: RunStore | None = None
    tool_journal: ToolInvocationJournal | None = None
    resume_command_base: tuple[str, ...] = ("austere",)
    # Reviewer model for the command safety review (auto_edits mode).
    # Accepts a resolved config dict or a zero-arg callable resolved lazily on
    # first review, so a missing reviewer API key degrades to `unavailable` at
    # review time instead of failing sessions that never trigger a review.
    # None = fall back to the main llm_config (a separate lazily-built client
    # instance, never self._llm).
    safety_review_llm_config: dict | Callable[[], dict | None] | None = None
    safety_review_timeout: float | None = None
    # Executor for the spawn tool (explore). None = the tool is not
    # registered; subagent runtimes are built with None, which is what caps
    # spawn nesting at one level.
    subagent_executor: SubagentExecutor | None = None
    # Background spawn capability (run_in_background + subagent_kill + the
    # completion-notification drain). Default OFF: backgrounding is only
    # honest when the frontend consumes notifications (the REPL's reminder
    # channels + wake doorbell). A one-shot SDK ask() would otherwise get a
    # spawn confirmation, then cancel the exploration at close(); headless
    # embedders may opt in knowing completions surface only at the next
    # turn's begin_turn. With this off, every explore call runs on the
    # caller's await chain and the tool surface carries no background
    # promise.
    subagent_background: bool = False
    # Concurrency cap for background spawns; a spawn over the cap returns an
    # error tool result (no queueing). Overridable via setting.json subagent
    # section (see app/subagent.py defaults).
    subagent_max_concurrent: int = 4
    # Strict git scope for unattended runtimes: escalate when the discovered
    # repository root lies outside the workspace (see GitToolset).
    git_confine_to_workspace: bool = False
    # PolicySet is built eagerly so the frontend can share it (e.g. Shift+Tab
    # cycling `policy.approval_mode` must update the same instance the
    # ToolExecutor consults).
    policy: PolicySet = field(default_factory=build_default_tool_policy)

    run: Run = field(init=False)
    history: HistoryStore = field(init=False)
    model_router: ModelRouter = field(init=False, default=None)
    _llm: object = field(init=False, default=None)
    provider: ToolProvider = field(init=False, default=None)
    executor: ToolExecutor = field(init=False, default=None)
    approval_callback: object = field(init=False, default=None)
    _safety_reviewer: CommandSafetyReviewer | None = field(init=False, default=None)
    bash_approval_prefix_store: BashApprovalPrefixStore = field(init=False)
    tool_output_store: ToolOutputStore | None = field(init=False, default=None)
    plan_file_store: PlanFileStore = field(init=False)
    subagent_output_store: SubagentOutputStore = field(init=False)
    subagent_registry: SubagentTaskRegistry | None = field(init=False, default=None)
    resource_resolver: AustereResourceResolver = field(init=False)
    skill_registry: SkillRegistry = field(init=False)
    _active_configs: list[MCPServerConfig] = field(init=False, default_factory=list)
    latest_run_used_workspace_fallback: bool = field(init=False, default=False)
    _active_checkpoint_id: str = field(init=False, default="")
    _memory_initialization_error: str | None = field(init=False, default=None)
    # True only when the runtime auto-resolved its own instruction bundle
    # (constructed with instructions=None). A caller-provided bundle is owned by
    # the caller and must not be overwritten by runtime re-resolution.
    _runtime_owned_instructions: bool = field(init=False, default=False)
    _instruction_cwd_path: Path = field(init=False)
    _workspace_roots: tuple[Path, ...] = field(init=False, default_factory=tuple)
    _current_project_memory_id: str = field(init=False, default="")
    # Internal registries, not part of the constructor/SDK surface.
    # runtime_reminder_providers run once per user turn in begin_turn();
    # tool_reminder_providers run per tool observation after the batch lands
    # in history (wired into GraphEngine by the runners).
    runtime_reminder_providers: list[RuntimeReminderProvider] = field(init=False, default_factory=list)
    tool_reminder_providers: list[ToolReminderProvider] = field(init=False, default_factory=list)
    # summary_reminder_providers regenerate no-carry state projections right
    # after every summary the engine writes (wired via GraphEngine's
    # summary_reminder_provider by the runners).
    summary_reminder_providers: list[RuntimeReminderProvider] = field(init=False, default_factory=list)
    # One-shot notices consumed by the built-in begin_turn reminder providers.
    # In-process only, never persisted: losing one to a crash costs only the
    # advisory text (the synthesized observations stay in history).
    _interrupt_notice: tuple[str, int] | None = field(init=False, default=None)
    _recovery_notice: str | None = field(init=False, default=None)
    _lost_subagent_notice: str | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        self._instruction_cwd_path = (
            (Path(self.instruction_cwd) if self.instruction_cwd is not None else Path.cwd())
            .expanduser()
            .resolve(strict=False)
        )
        self._workspace_roots = self._resolve_instruction_workspaces(self._instruction_cwd_path)
        self._current_project_memory_id = self._derive_project_memory_id(self._workspace_roots[0])
        self.bash_approval_prefix_store = BashApprovalPrefixStore(self._instruction_cwd_path)
        self.bash_approval_prefix_store.install_into_policy(self.policy)
        if self.memory_enabled:
            self._bootstrap_memory_store()
        self.skill_registry = SkillRegistry(
            builtin_root=builtin_skills_root(),
            global_root=self._skills_root_path(),
            project_roots=[path / ".austere" / "skills" for path in self._workspace_roots],
        )
        if self.instructions is None:
            self.instructions = self._resolve_runtime_instructions()
            self._runtime_owned_instructions = True
        if self.run_store is None:
            self.run_store = SQLiteRunStore(self.run_store_path)
        if isinstance(self.run_store, SQLiteRunStore):
            self.tool_output_store = ToolOutputStore(self.run_store.runs_root)
        # Plan drafts live beside the run's persisted data when the store has a
        # disk root; a memory run store gets a lazily created temp root instead
        # (the plan file is a live-session working file, not run persistence).
        self.plan_file_store = PlanFileStore(
            self.run_store.runs_root if isinstance(self.run_store, SQLiteRunStore) else None
        )
        # Subagent answers mirror the plan-draft placement (disk root beside
        # the persisted run, temp root for memory stores). Built even without
        # a subagent executor: resuming a run that spawned subagents must be
        # able to read the answers back regardless of this session's tooling.
        self.subagent_output_store = SubagentOutputStore(
            self.run_store.runs_root if isinstance(self.run_store, SQLiteRunStore) else None
        )
        if self.subagent_executor is not None and self.subagent_background:
            self.subagent_registry = SubagentTaskRegistry(
                executor=self.subagent_executor,
                output_store=self.subagent_output_store,
                max_concurrent=self.subagent_max_concurrent,
            )
        if self.tool_journal is None:
            self.tool_journal = self._build_tool_journal()
        self.run = self._new_run()
        self.history = self.run.history
        self.resource_resolver = AustereResourceResolver.for_runtime(
            tool_output_store=self.tool_output_store,
            current_run_id=lambda: self.run.id,
            memory_root=self._memory_root_path() if self.memory_enabled else None,
            current_workspace_id=self._current_workspace_id if self.memory_enabled else None,
            plan_file_store=self.plan_file_store,
            subagent_output_store=self.subagent_output_store,
        )
        # Built-in plan-approval reminder: fires right after an approved
        # exit_plan_mode lands in history, then nothing further is tracked.
        self.register_tool_reminder_provider(self._plan_approval_reminders)
        # Recovery-notice drain for direct resumes (open-batch case).
        self.register_tool_reminder_provider(self._recovery_tool_reminders)
        self.register_tool_reminder_provider(self._lost_subagent_tool_reminders)
        # Mid-turn background completion: the exit surfaces right after the
        # tool batch that was running when the task finished.
        self.register_tool_reminder_provider(self._background_completion_tool_reminders)
        self.register_tool_reminder_provider(self._subagent_completion_tool_reminders)
        # Task snapshot refresh behind an approved plan exit (no-op via dedup
        # unless a plan-mode compaction dropped the previous snapshot).
        self.register_tool_reminder_provider(self._plan_exit_task_reminders)
        # Built-in begin_turn reminders, in injection order: world-state
        # uncertainty first (crash recovery), then why the previous turn was
        # cut short, then the standing task snapshot.
        self.register_runtime_reminder_provider(self._recovery_reminders)
        self.register_runtime_reminder_provider(self._lost_subagent_reminders)
        self.register_runtime_reminder_provider(self._interrupt_reminders)
        # Background-completion notice goes before the standing task snapshot:
        # "why the world changed" reads before "what remains to do".
        self.register_runtime_reminder_provider(self._background_completion_reminders)
        self.register_runtime_reminder_provider(self._subagent_completion_reminders)
        self.register_runtime_reminder_provider(self._task_reminders)
        # The task snapshot is a regenerable projection (carry=False):
        # compaction drops the stale copy and this regenerates a fresh one
        # behind the summary — or nothing, when every task completed mid-turn.
        self.register_summary_reminder_provider(self._task_reminders)

    @staticmethod
    def _new_history() -> HistoryStore:
        return HistoryStore()

    @classmethod
    def _new_run(cls) -> Run:
        return Run(id=str(uuid.uuid4()), history=cls._new_history())

    async def start(self, approval_callback, user_question_callback=None) -> None:
        self.approval_callback = approval_callback
        self._llm = self._create_llm()
        self._apply_llm_context_window()
        self.model_router = SingleModelRouter(self._llm)
        tool_mode = self._effective_tool_mode()
        cwd = self._instruction_cwd_path
        first_party = build_first_party_provider(
            FirstPartyToolConfig(
                tool_mode=tool_mode,
                workspace=[str(path) for path in self._instruction_workspaces(cwd)],
                minimal_env=self.minimal_env,
                env_allow=self.env_allow,
                sandbox_writable=self.sandbox_writable,
                readonly_roots_provider=self._filesystem_readonly_roots,
                resource_resolver=self.resource_resolver,
                skill_registry=self.skill_registry,
                task_state_provider=lambda: self.run.state.data,
                plan_state_provider=lambda: self.run.state.data,
                plan_file_store=self.plan_file_store,
                current_run_id=lambda: self.run.id,
                enter_plan_mode_enabled=self.plan_mode_tool,
                subagent_executor=self.subagent_executor,
                subagent_registry=self.subagent_registry,
                git_confine_to_workspace=self.git_confine_to_workspace,
            )
        )
        providers: list[ToolProvider] = [first_party]
        self._active_configs = []
        if self.mcp_server_configs:
            self._active_configs = list(self.mcp_server_configs)
            providers.append(await build_mcp_provider(self.mcp_server_configs))
        composite = CompositeToolProvider(providers)
        # Restrict the tool surface at the listing layer so filtered tools never
        # reach the LLM. The wrapper owns lifecycle (delegates close), so MCP
        # subprocesses are still torn down via getattr(self.provider, "close").
        if self.tool_selection is not None and not self.tool_selection.is_empty():
            self.provider = FilteredToolProvider(
                composite,
                self.tool_selection,
                # Plan mode must always keep its drafting surface and its
                # model-usable exit: a selection that filtered write_plan or
                # exit_plan_mode out would strand an entered plan mode (denied
                # at both listing and invoke). The react surface never lists
                # these tools anyway (build_context_builders strips them), so
                # the exemption widens nothing outside plan mode.
                exempt_names=PLAN_MODE_ONLY_TOOLS,
            )
        else:
            self.provider = composite
        self._safety_reviewer = self._build_safety_reviewer()
        self.executor = ToolExecutor(
            self.provider,
            policy=self.policy,
            approval_callback=approval_callback,
            user_question_callback=user_question_callback,
            journal=self.tool_journal,
            mutation_recorder=self.run_store,
            checkpoint_id_provider=self.active_checkpoint_id,
            output_store=self.tool_output_store,
            display_path_mapper=self.resource_resolver.display_uri_for_path,
            safety_reviewer=self._safety_reviewer,
            execution_sandboxed=self._execution_sandboxed(tool_mode),
            plan_state_provider=lambda: self.run.state,
        )

    @staticmethod
    def _execution_sandboxed(tool_mode: str) -> bool:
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

    def _build_safety_reviewer(self) -> CommandSafetyReviewer:
        # Lazy factory: config resolution AND client construction both happen
        # on the first command review, so a missing reviewer API key (or any
        # resolve error) surfaces there as `unavailable` — never as a startup
        # failure for sessions that never trigger a review. The
        # fallback builds a second client from the main llm_config instead of
        # sharing self._llm, so a review can never interleave with an in-flight
        # session stream.
        def _create_reviewer_llm() -> object:
            source = self.safety_review_llm_config
            config = source() if callable(source) else source
            return LLMFactory.create_llm(**dict(config or self._llm_config_for_create()))

        return CommandSafetyReviewer(
            llm_factory=_create_reviewer_llm,
            timeout_seconds=self.safety_review_timeout or DEFAULT_SAFETY_REVIEW_TIMEOUT_SECONDS,
            # Trusted scope context for the review prompt: lets the reviewer
            # judge in-workspace vs out-of-workspace reads.
            workspace_roots=[str(path) for path in self._workspace_roots],
        )

    def remember_bash_approval_prefix(self, invocation: ToolInvocation) -> str:
        pattern = derive_bash_approval_pattern(invocation.arguments)
        saved = self.bash_approval_prefix_store.add(pattern)
        self.bash_approval_prefix_store.install_into_policy(self.policy)
        return saved

    async def close(self) -> None:
        # Subagent tasks first, while the loop is fully healthy: each cancel
        # propagates into a sub-run whose own close() needs the loop.
        registry = getattr(self, "subagent_registry", None)
        if registry is not None:
            await registry.aclose()
        safety_reviewer = getattr(self, "_safety_reviewer", None)
        if safety_reviewer is not None:
            await safety_reviewer.close()
        llm_close = getattr(getattr(self, "_llm", None), "close", None)
        close = getattr(self.provider, "close", None)
        if close is None:
            if llm_close is not None:
                result = llm_close()
                if inspect.isawaitable(result):
                    await result
            return

        try:
            result = close()
            if inspect.isawaitable(result):
                await result
        finally:
            if llm_close is not None:
                result = llm_close()
                if inspect.isawaitable(result):
                    await result

    def _reset_turn_notices(self) -> None:
        # The one-shot notices describe the run they were stashed for; every
        # entry point that replaces self.run must drop them or the next
        # begin_turn would inject another run's warning.
        self._interrupt_notice = None
        self._recovery_notice = None
        self._lost_subagent_notice = None

    def clear_history(self) -> None:
        self.run = self._new_run()
        if self.subagent_registry is not None:
            # Run switch: tasks owned by the old run can never deliver to the
            # fresh one — cancel the running, shed the undrained. (Same
            # settlement as the in-process load_run path.)
            self.subagent_registry.reconcile_for_run(self.run.id)
        self.history = self.run.history
        self._reset_turn_notices()
        self.force_compact = False
        self._active_checkpoint_id = ""
        if self._runtime_owned_instructions:
            self.instructions = self._resolve_runtime_instructions()

    def _create_llm(self) -> object:
        return LLMFactory.create_llm(**self._llm_config_for_create())

    def _llm_config_for_create(self) -> dict:
        config = dict(self.llm_config)
        if config.get("provider") == "openrouter" and config.get("openrouter_session"):
            config["current_run_id"] = lambda: self.run.id
        if config.get("provider") == "openai_responses":
            config["current_run_id"] = lambda: self.run.id
        return config

    def _apply_llm_context_window(self) -> None:
        capabilities = getattr(self._llm, "capabilities", None)
        context_window = getattr(capabilities, "context_window", None)
        if context_window is None:
            return
        try:
            limit = int(context_window)
        except (TypeError, ValueError):
            return
        if limit > 0:
            self.token_budget = min(self.token_budget, limit)

    def begin_turn(
        self,
        user_input: str,
        *,
        attachments: Sequence[AttachmentInput] | None = None,
        on_event: Callable[[Event], None] | None = None,
    ) -> Run:
        # Plan mode is persistent: ordinary user input does NOT cancel it, so
        # a clarification exchange during planning stays in plan mode. Exit is
        # an approved exit_plan_mode call or an explicit user command.
        self._cancel_pending_tool_calls_before_new_input()
        # The gate's no-progress flag is scoped to one uninterrupted pass:
        # new user input adds fresh compactable material, so "the last
        # compaction could not shrink the context" no longer follows.
        self.run.state.data.pop(COMPACT_COMPLETED_KEY, None)
        awaiting_human = is_awaiting_human(self.run.state)
        self.clear_resume_graph()
        self.create_run_checkpoint(kind="turn_start", summary=self._input_checkpoint_summary(user_input))
        user_message = ingest_user_attachments(user_input, attachments, self.run.artifacts)
        self.history.append_message(user_message)
        self._append_runtime_reminders(on_event=on_event)
        self.run.state.done = False
        if awaiting_human:
            mark_human_input_ready(self.run.state)
            self.run.state.current_node = "human"
        else:
            clear_human_state(self.run.state)
            self.run.state.current_node = None
        if self.force_compact:
            self.run.state.data["force_compact"] = True
            self.force_compact = False
        return self.run

    def begin_wake_turn(self, *, on_event: Callable[[Event], None] | None = None) -> Run | None:
        """Start a turn with no user message, opened by a background-completion
        reminder (bash task exits and/or subagent completions).

        The wake mechanism only creates an injection opportunity: notification
        content and the one-shot drain flag are shared with the begin_turn and
        tool-batch channels. Returns None — leaving run state untouched — when
        nothing is pending (already drained elsewhere, or task killed), so a
        stale doorbell never produces an empty turn whose history would end
        without a user-role message. Plan mode defers the bash source only
        (bash_output/bash_kill are planner-unavailable); subagent completions
        wake a planning session normally — see _subagent_completion_reminders.

        Peek → checkpoint → append → mark, in that order: the checkpoint write
        can fail (real store I/O, no internal catch), and a failure must not
        consume the notification — marking only after the notice is in history
        keeps the exit deliverable by a later channel. The whole sequence is
        synchronous (no await), and nothing else drains while no turn is
        active, so peek/mark cannot race.
        """
        bash_pending = (
            () if is_plan_active(self.run.state) else shell_background.pending_exit_notifications(self.run.id)
        )
        subagent_pending = (
            self.subagent_registry.pending_completion_notifications(self.run.id)
            if self.subagent_registry is not None
            else ()
        )
        if not bash_pending and not subagent_pending:
            return None
        self._cancel_pending_tool_calls_before_new_input()
        self.run.state.data.pop(COMPACT_COMPLETED_KEY, None)
        awaiting_human = is_awaiting_human(self.run.state)
        self.clear_resume_graph()
        self.create_run_checkpoint(kind="turn_start", summary="[background completion wake]")
        reminders: tuple[RuntimeReminder, ...] = ()
        if bash_pending:
            reminders += self._build_background_completion_reminder(bash_pending)
        if subagent_pending:
            reminders += self._build_subagent_completion_reminder(subagent_pending)
        append_split_reminders(self.history, reminders, HistoryMetadata(run_id=self.run.id))
        if bash_pending:
            shell_background.mark_exit_notified([entry.task_id for entry in bash_pending])
        if subagent_pending:
            self.subagent_registry.mark_notified([entry.task_id for entry in subagent_pending])
        # Display emission strictly after append+mark: a checkpoint failure
        # above never shows a bubble for an unconsumed notification, and a
        # shown bubble always means the model-side notice is established.
        self._emit_reminder_display_events(reminders, on_event)
        # Remaining providers (recovery/interrupt notices, task snapshot); the
        # background provider sees the marked tasks and contributes nothing.
        self._append_runtime_reminders(on_event=on_event)
        self.run.state.done = False
        if awaiting_human:
            mark_human_input_ready(self.run.state)
            self.run.state.current_node = "human"
        else:
            clear_human_state(self.run.state)
            self.run.state.current_node = None
        return self.run

    def register_runtime_reminder_provider(self, provider: RuntimeReminderProvider) -> None:
        self.runtime_reminder_providers.append(provider)

    def register_tool_reminder_provider(self, provider: ToolReminderProvider) -> None:
        self.tool_reminder_providers.append(provider)

    def register_summary_reminder_provider(self, provider: RuntimeReminderProvider) -> None:
        self.summary_reminder_providers.append(provider)

    def collect_tool_reminders(self, observation: ToolObservation) -> tuple[RuntimeReminder, ...]:
        """Fail-safe collector the runners wire into GraphEngine."""
        return collect_tool_reminders(self.tool_reminder_providers, observation)

    def collect_summary_reminders(self) -> tuple[RuntimeReminder, ...]:
        """Fail-safe collector the runners wire into GraphEngine."""
        return collect_runtime_reminders(self.summary_reminder_providers)

    def _plan_approval_reminders(self, observation: ToolObservation) -> tuple[RuntimeReminder, ...]:
        """Same-turn execution nudge after an approved exit_plan_mode.

        The exit result's execute-now directive is a tool-role message and the
        react profile (switched back at the same moment) carries no
        plan-execution rule, so a soft miss parks the run at HumanNode. A
        user-role reminder right behind the observation is the strongest
        signal the next LLM call reads. Actor-neutral wording on purpose: in
        `auto` approval mode no human reviewed the plan.
        """
        if observation.tool_name != EXIT_PLAN_MODE_TOOL or observation.result.status != "ok":
            return ()
        return self._plan_approval_reminder_content(_approved_file_from_result(observation.result))

    @staticmethod
    def _plan_approval_reminder_content(name: str) -> tuple[RuntimeReminder, ...]:
        uri = plan_uri(name) if name else "austere://plans/"
        return (
            RuntimeReminder(
                name="plan_approved",
                content=(
                    f"The plan at {uri} was just approved under the current approval "
                    "policy; plan mode is off and the full tool surface is available. "
                    "Begin executing that plan now with tool calls: do not stop at an "
                    "acknowledgement, do not ask for another confirmation, and do not "
                    "re-plan unless the user asks. If the task tools are available, "
                    "first convert the plan's steps into tasks with task_create and "
                    "work through them in order. Re-read the plan with read_file if "
                    "it is no longer in context."
                ),
            ),
        )

    def _plan_exit_task_reminders(self, observation: ToolObservation) -> tuple[RuntimeReminder, ...]:
        """Restore task visibility right after an approved plan exit.

        A compaction during planning drops the previous task snapshot
        (no-carry) and regenerates nothing (the provider is plan-mode
        silent), while the exit directive tells the model to convert plan
        steps into tasks — without the snapshot it duplicates existing ones.
        The exit tool flipped the flag off before its observation landed, so
        _task_reminders runs normally here; when the old snapshot is still
        visible its dedup makes this a no-op.
        """
        if observation.tool_name != EXIT_PLAN_MODE_TOOL or observation.result.status != "ok":
            return ()
        return self._task_reminders()

    def _recovery_reminders(self) -> tuple[RuntimeReminder, ...]:
        """One-shot drain of the crash-recovery notice.

        The synthesized unknown-outcome observations only say the tool "may
        have executed"; the notice adds the actionable half — verify real
        state before retrying. A load with a closed batch appends it to
        history directly; the stash only holds the open-batch case, drained
        by whichever comes first: the first post-resume tool batch
        (_recovery_tool_reminders) or the next begin_turn.
        """
        notice = self._recovery_notice
        self._recovery_notice = None
        if not notice:
            return ()
        return (RuntimeReminder(name="crash_recovery", content=notice),)

    def _recovery_tool_reminders(self, observation: ToolObservation) -> tuple[RuntimeReminder, ...]:
        """Tool-channel drain for a direct resume that never hits begin_turn.

        Called per observation; the first call of the resumed batch drains
        the stash and the engine appends the reminder once, after the whole
        batch — the legal position the load-time append could not take.
        """
        return self._recovery_reminders()

    def _interrupt_reminders(self) -> tuple[RuntimeReminder, ...]:
        """One-shot explanation of a user stop before the new turn's work.

        Without it the model reads the synthesized denied observations as
        tool failures and tends to re-run them; a mid-text stop leaves no
        trace at all.
        """
        notice = self._interrupt_notice
        self._interrupt_notice = None
        if notice is None:
            return ()
        reason, canceled_count = notice
        parts = [
            f"The previous turn was stopped before it finished: {reason}. "
            "Treat this as a deliberate interruption, not an error."
        ]
        if canceled_count:
            calls = "call was" if canceled_count == 1 else "calls were"
            parts.append(
                f"{canceled_count} pending tool {calls} canceled before execution — "
                "the calls did not fail. Do not automatically re-run them; "
                "respond to the user's latest message first and re-issue a "
                "canceled call only if the new request needs it."
            )
        else:
            parts.append("Respond to the user's latest message first.")
        return (RuntimeReminder(name="turn_interrupted", content=" ".join(parts)),)

    def _background_completion_reminders(self) -> tuple[RuntimeReminder, ...]:
        """One-shot notice for background tasks that exited unseen.

        Single drain source for the begin_turn and tool-batch channels
        (begin_wake_turn peeks/marks around its checkpoint itself, via the
        same builder), so a task's exit reaches the model exactly once
        (bash_output reading an exited status marks the task notified too).
        Marking before return is safe on these channels: the only step after
        the drain is an in-memory history append. Plan mode returns without
        draining — bash_output/bash_kill are planner-unavailable, so the
        notice waits for the next react-surface injection point instead of
        dead-ending a planning session.
        """
        if is_plan_active(self.run.state):
            return ()
        pending = shell_background.pending_exit_notifications(self.run.id)
        if not pending:
            return ()
        reminders = self._build_background_completion_reminder(pending)
        shell_background.mark_exit_notified([entry.task_id for entry in pending])
        return reminders

    @staticmethod
    def _build_background_completion_reminder(
        pending: Sequence[shell_background.BackgroundTaskExit],
    ) -> tuple[RuntimeReminder, ...]:
        output_tool = "shell_output" if os.name == "nt" else "bash_output"
        lines = [
            f"- task '{entry.task_id}' (pid {entry.pid}, command: "
            f"{sanitize_reminder_value(entry.command)}) exited with code {entry.exit_code}"
            for entry in pending
        ]
        content = (
            "Background task(s) finished:\n"
            + "\n".join(lines)
            + f"\nRead any remaining output with {output_tool}(task_id=...). "
            "If work was waiting on this task, continue it; otherwise briefly "
            "report the exit to the user and stop. If the user has sent a new "
            "message, address that first."
        )
        return (
            RuntimeReminder(
                name="background_task_completed",
                content=content,
                display_event=ReminderDisplayEvent(
                    kind=EventKind.BACKGROUND_TASK_NOTIFIED.value,
                    payload={
                        "tasks": [
                            {"task_id": entry.task_id, "command": entry.command, "exit_code": entry.exit_code}
                            for entry in pending
                        ]
                    },
                ),
            ),
        )

    def _background_completion_tool_reminders(self, observation: ToolObservation) -> tuple[RuntimeReminder, ...]:
        """Tool-channel drain: called per observation, the first call of a
        batch drains and the rest see an empty pending set."""
        return self._background_completion_reminders()

    def _subagent_completion_reminders(self) -> tuple[RuntimeReminder, ...]:
        """One-shot notice for background subagent tasks that completed unseen.

        Same drain discipline as the bash provider above (peek → build →
        mark), with one deliberate difference: plan mode does NOT defer.
        explore is planner-listable and its results are read-only planning
        material — deferring would starve a planning session of the very
        explorations it spawned.
        """
        registry = self.subagent_registry
        if registry is None:
            return ()
        pending = registry.pending_completion_notifications(self.run.id)
        if not pending:
            return ()
        reminders = self._build_subagent_completion_reminder(pending)
        registry.mark_notified([entry.task_id for entry in pending])
        return reminders

    def _subagent_completion_tool_reminders(self, observation: ToolObservation) -> tuple[RuntimeReminder, ...]:
        """Tool-channel drain: first observation of a batch drains, the rest
        see an empty pending set."""
        return self._subagent_completion_reminders()

    def _build_subagent_completion_reminder(
        self, pending: Sequence[SubagentTaskCompletion]
    ) -> tuple[RuntimeReminder, ...]:
        """Completion notice carrying each answer inline or by reference.

        Short answers ride the reminder whole (the same context cost the sync
        tool result would have had); long ones ship a head preview — bounded
        by lines AND characters, so a single-line blob cannot blow past the
        inline budget — plus the austere://subagent/ URI for read_file. A
        missing answer file (persistence failed on the completion path)
        degrades to full inline so the content is never lost. The per-task
        header line is a stable marker the resume-time lost-subagent scan
        matches — wording changes must keep `subagent task '<id>' … finished`
        intact.
        """
        headers: list[str] = []
        sections: list[str] = []
        display_tasks: list[dict] = []
        for entry in pending:
            text = outcome_to_text(entry.outcome).strip()
            uri = subagent_uri(entry.task_id)
            persisted = self.subagent_output_store.exists(self.run.id, f"{entry.task_id}.md")
            headers.append(
                f"- subagent task '{entry.task_id}' ({sanitize_reminder_value(entry.task_brief)}) "
                f"finished: status={entry.outcome.status}"
            )
            if len(text) <= _SUBAGENT_INLINE_MAX_CHARS or not persisted:
                body = defuse_reminder_tags(text) or "(empty answer)"
                where = f" (also saved at {uri})" if persisted else ""
                sections.append(f"[task {entry.task_id} answer{where}]\n{body}")
            else:
                head = "\n".join(text.splitlines()[:_SUBAGENT_SUMMARY_LINES])[:_SUBAGENT_INLINE_MAX_CHARS]
                body = defuse_reminder_tags(head)
                sections.append(f"[task {entry.task_id} preview (truncated; read the full answer at {uri})]\n{body}")
            display_tasks.append(
                {
                    "task_id": entry.task_id,
                    "status": entry.outcome.status,
                    "uri": uri,
                    "task": entry.task_brief,
                    "summary": body,
                    "cost": outcome_cost_metadata(entry.outcome),
                }
            )
        content = (
            "Background subagent task(s) finished:\n"
            + "\n".join(headers)
            + "\n\n"
            + "\n\n".join(sections)
            + "\n\nIf work was waiting on these results, continue it now; "
            "otherwise report the findings briefly to the user and stop. If "
            "the user has sent a new message, address that first."
        )
        return (
            RuntimeReminder(
                name="subagent_task_completed",
                content=content,
                display_event=ReminderDisplayEvent(
                    kind=EventKind.SUBAGENT_TASK_NOTIFIED.value,
                    payload={"tasks": display_tasks},
                ),
            ),
        )

    def _lost_subagent_reminders(self) -> tuple[RuntimeReminder, ...]:
        """One-shot drain of the resume-time lost-subagent notice.

        The spawn promise ("you will be notified") outlives the registry:
        after a restart no notification can ever arrive, and without this
        notice the model idles on it indefinitely.
        """
        notice = self._lost_subagent_notice
        self._lost_subagent_notice = None
        if not notice:
            return ()
        return (RuntimeReminder(name="subagent_lost", content=notice),)

    def _lost_subagent_tool_reminders(self, observation: ToolObservation) -> tuple[RuntimeReminder, ...]:
        """Tool-channel drain for a direct resume that never hits begin_turn."""
        return self._lost_subagent_reminders()

    def _task_reminders(self) -> tuple[RuntimeReminder, ...]:
        """Task-list snapshot while unfinished tasks exist.

        The task state feeds only the TUI panel; after a compaction the model
        loses every task-tool result and forgets the list. Skipped in plan
        mode, where the task tools are not on the surface at all.

        Snapshots are persistent history messages, so growth control matters:
        only unfinished tasks are listed (completed ones fold into a count,
        blockedBy keeps only still-unfinished dependencies), and an unchanged
        snapshot is not re-injected while an identical one is still visible
        after the latest summary — compaction drops old snapshots from the
        window, which makes the visibility check false and re-injects.
        """
        if is_plan_active(self.run.state):
            return ()
        container = self.run.state.data.get(TASK_STATE_KEY)
        items = container.get("items") if isinstance(container, dict) else None
        tasks = [task for task in items.values() if isinstance(task, dict)] if isinstance(items, dict) else []
        unfinished = [task for task in tasks if task.get("status") in ("pending", "in_progress")]
        latest_snapshot = self._latest_visible_task_snapshot_text()
        if not unfinished:
            # Nothing left to work on. If an older snapshot still claims
            # unfinished work, supersede it with a tombstone (the contract
            # makes the model trust the latest reminder); with no snapshot in
            # the window there is nothing to correct.
            if latest_snapshot is None:
                return ()
            content = (
                _TASK_SNAPSHOT_HEADER + "\nNo unfinished tasks remain — every previously listed "
                "task is completed or removed. Disregard older task "
                "snapshots."
            )
            if content in latest_snapshot:
                return ()
            return (RuntimeReminder(name="task_list", content=content, carry=False),)
        status_by_id = {str(task.get("id")): task.get("status") for task in tasks}
        lines = []
        for task in unfinished:
            # subject/owner/blockedBy are model tool arguments, often derived
            # from user or external content — defuse reminder tags so the
            # data cannot break out of the reminder envelope.
            subject = sanitize_reminder_value(str(task.get("subject")))
            owner = str(task.get("owner") or "")
            owner_part = f" owner={sanitize_reminder_value(owner)}" if owner else ""
            open_deps = [
                sanitize_reminder_value(str(dep))
                for dep in (task.get("blockedBy") or [])
                if status_by_id.get(str(dep)) in ("pending", "in_progress")
            ]
            blocked = f" blockedBy={open_deps}" if open_deps else ""
            lines.append(f"[{task.get('id')}] ({task.get('status')}) {subject}{owner_part}{blocked}")
        completed_count = sum(1 for task in tasks if task.get("status") == "completed")
        completed_line = f"\n({completed_count} completed task(s) not shown)" if completed_count else ""
        content = (
            _TASK_SNAPSHOT_HEADER
            + "\n"
            + "\n".join(lines)
            + completed_line
            + "\nAddress the user's latest message first, then keep working "
            "through the unfinished tasks, updating each with task_update as "
            "you go. Clean up tasks that are no longer relevant."
        )
        if latest_snapshot is not None and content in latest_snapshot:
            return ()
        return (RuntimeReminder(name="task_list", content=content, carry=False),)

    def _latest_visible_task_snapshot_text(self) -> str | None:
        """Message text of the most recent task snapshot after the latest summary.

        Dedup compares against the MOST RECENT snapshot only, never any older
        one: after a state revert (pending -> in_progress -> pending) an
        any-match test would find the older twin, suppress the injection,
        and leave the stale snapshot as the model's latest — which the
        reminder contract tells the model to trust. Window-based, not
        bookkeeping-based, on purpose: a remembered fingerprint would keep
        skipping after a compaction dropped the old snapshot from the
        window — the exact forgetting this provider fixes.
        """
        summary = self.history.latest_summary()
        window = self.history.items_after(summary.id) if summary is not None else self.history.items()
        latest_text: str | None = None
        for item in window:
            if item.kind != HistoryItemKind.MESSAGE or not item.metadata.runtime_reminder:
                continue
            text = llm_message_text(item.content)
            if _TASK_SNAPSHOT_HEADER in text:
                latest_text = text
        return latest_text

    def _append_runtime_reminders(self, *, on_event: Callable[[Event], None] | None = None) -> None:
        # Reminders are ordinary history messages appended right after the
        # user message, so their position never moves across LLM calls
        # (prompt-cache friendly). The metadata flag keeps them out of
        # replay views and compaction transcripts; append_split_reminders
        # separates turn-scoped directives from regenerable projections.
        reminders = collect_runtime_reminders(self.runtime_reminder_providers)
        if reminders:
            append_split_reminders(self.history, reminders, HistoryMetadata(run_id=self.run.id))
            self._emit_reminder_display_events(reminders, on_event)

    def _emit_reminder_display_events(
        self,
        reminders: Sequence[RuntimeReminder],
        on_event: Callable[[Event], None] | None,
    ) -> None:
        """Emit the UI events carried by injected reminders (run scope).

        Timing contract: called strictly AFTER the reminders are appended to
        history (and, for the background notice, after mark_exit_notified) —
        the emission is a display side channel and must never be able to lose
        the model-side notice. ``run.events.append`` stays outside the guard
        (an in-memory append that must not fail silently keeps the event
        replayable even when the UI callback breaks); only the callback is
        fail-safe. ``ts`` is taken at emission, after the reminder messages,
        so replay ordering by timestamp lands the event behind them.
        """
        for reminder in reminders:
            display = reminder.display_event
            if display is None:
                continue
            try:
                event = Event(
                    run_id=self.run.id,
                    step_id="",
                    node_id="",
                    kind=EventKind(display.kind),
                    payload=dict(display.payload),
                )
            except Exception:
                logger.exception("reminder display event construction failed")
                continue
            self.run.events.append(event)
            if on_event is None:
                continue
            try:
                on_event(event)
            except Exception:
                logger.exception("reminder display event delivery failed")

    def begin_manual_compact(self) -> Run:
        self._manual_compact_input_boundary()
        self.run.state.done = False
        clear_human_state(self.run.state)
        self.run.state.current_node = "compact"
        self.run.state.data[RESUME_GRAPH_KEY] = MANUAL_COMPACT_GRAPH
        return self.run

    def _manual_compact_input_boundary(self) -> bool:
        """/compact 的用户输入边界:取消未决工具调用、清陈旧压缩标志。

        /compact 不只是压缩命令,也是一次用户输入边界——分级 skip 路径不跑
        compact 图,也必须执行这段清理,否则被中断 turn 的 pending 工具调用
        会活过一次"成功"的 /compact,被之后的裸 /resume 真正执行。幂等:
        分级后落到图路径时 begin_manual_compact 再跑一次也安全。
        返回是否改动了持久化运行状态——skip 路径据此决定 checkpoint
        (USER_STOP_REQUESTED 是瞬态键,不计入)。
        """
        had_pending = bool(self.run.state.pending_tool_calls)
        had_completed_flag = COMPACT_COMPLETED_KEY in self.run.state.data
        # _cancel_pending_tool_calls_before_new_input 顺带清掉的
        # plan_enter_used_this_turn 也是持久化键,同样计入。
        had_plan_entry_flag = plan_entry_used(self.run.state)
        reason = self._cancel_pending_tool_calls_before_new_input(
            "manual /compact requested before pending tool execution completed"
        )
        self.run.state.data.pop(COMPACT_COMPLETED_KEY, None)
        self.force_compact = False
        return had_pending or had_completed_flag or had_plan_entry_flag or reason is not None

    async def manual_compact_first_tier(self) -> ManualCompactTier | None:
        """手动 /compact 的第一级:输入边界清理、全量淘汰合格工具结果,
        再判定是否还需要 LLM 压缩。

        与自动路径不同,手动淘汰无当前 turn 豁免(覆盖范围与全量压缩一致)。
        token 计数关闭(token_budget <= 0)时返回 None:分级不可用,调用方
        保持旧的直接全量压缩行为(输入边界清理由 begin_manual_compact 执行)。
        skip_llm 表示淘汰后投影已在 trigger 之内,LLM 压缩可以跳过。
        """
        if self.token_budget <= 0:
            return None
        boundary_changed = self._manual_compact_input_boundary()
        position_consumed = False
        if not is_awaiting_human(self.run.state):
            # /compact 消费被中断 turn 的执行位置,并统一到与图路径一致的
            # human 等待终态(旧 /compact 必经 compact→human,从不保留可恢复
            # 位置;/runs 也始终显示 waiting)。否则停在 llm/gate/compact 的
            # 旧轮次会活过一次"成功"的 /compact,被裸 /resume 继续执行——
            # 包括残留 manual_compact resume 指针时,去跑一次刚被告知已
            # 跳过的全量压缩。
            position_consumed = True
            self.run.state.current_node = "human"
            mark_awaiting_human(self.run.state)
            self.clear_resume_graph()
        record = self._apply_manual_eviction()
        if record is not None or boundary_changed or position_consumed:
            # 跳过 LLM 时没有 engine checkpoint 会跑:标记、合成的 denied
            # 观察、弹掉的陈旧标志与被消费的执行位置都要在这里落盘,否则
            # 重启载回快照会复活旧状态。
            self.checkpoint_run(self.run)
        llm_context, _ = self.build_context_builders()
        window = await llm_context.build(self.run.history, node_id="gate", run_id=self.run.id)
        report = window.truncation_report
        overflow = report.overflow_tokens if report else 0
        return ManualCompactTier(record=record, skip_llm=overflow <= 0, context_tokens=window.estimated_tokens)

    def _apply_manual_eviction(self) -> EvictionRecord | None:
        history = self.run.history
        latest = history.latest_summary()
        raw_items = history.items_after(latest.id) if latest else history.items()
        # 先应用已有标记:已 stub 条目不再合格,floor 只会单调后移。
        items = apply_evictions(list(raw_items))
        counter = TiktokenCounter()

        def saving(item) -> int:
            return stub_token_saving(item, lambda messages: counter.count(messages, include_image_payload=False))

        record = propose_eviction(
            items,
            saving_for=saving,
            current_tokens=0,
            target_tokens=None,  # 无水位:淘汰全部合格候选
            reason="manual",
        )
        if record is None:
            return None
        history.append_eviction(record.to_content(), metadata=HistoryMetadata(run_id=self.run.id))
        return record

    def begin_plan_turn(
        self,
        user_input: str,
        *,
        attachments: Sequence[AttachmentInput] | None = None,
        on_event: Callable[[Event], None] | None = None,
    ) -> Run:
        """User-initiated plan-mode entry: flip the flag, then an ordinary turn.

        The user message is plain history — the context layer switches gate/llm
        to the planner profile via the plan-mode flag, not via message
        metadata.
        """
        activate_plan_mode(self.run.state, user_input, entered_by="user")
        return self.begin_turn(user_input, attachments=attachments, on_event=on_event)

    def exit_plan_mode(self) -> bool:
        """Explicit user exit (bare ``/plan``). Returns False when not active."""
        if not is_plan_active(self.run.state):
            return False
        deactivate_plan_mode(self.run.state)
        return True

    def _cancel_pending_tool_calls_before_new_input(self, default_reason: str = _DEFAULT_CANCEL_REASON) -> str | None:
        # If a previous turn left unmatched tool_calls in pending state (e.g.
        # max_auto_steps hit while current_node="tools", or the user pressed Ctrl+C
        # right after the LLM emitted tool_calls), the assistant message with
        # tool_calls is already in history but has no matching tool result.
        # OpenAI-shaped chat APIs reject that. Synthesize a denied
        # ToolObservation for each unmatched call with the real reason so the
        # history stays legal and the model can see why its plan was cut off.
        pending = list(self.run.state.pending_tool_calls)
        self.run.state.data.pop(InterruptStateKey.USER_STOP_REQUESTED.value, None)
        # New user input resets the per-turn agent plan-entry limit.
        clear_plan_entry_used(self.run.state)
        reason = self.run.state.data.pop(InterruptStateKey.CANCEL_REASON.value, None)
        if reason or pending:
            # Consumed by _interrupt_reminders at the next begin_turn. A
            # recorded reason without pending calls is a stop mid-text; it
            # still deserves the explanation.
            self._interrupt_notice = (reason or default_reason, len(pending))
        if pending:
            self._record_canceled_tool_calls(pending, reason or default_reason, self._pending_tool_node_id())
            self.run.state.pending_tool_calls = []
            self.run.state.data.pop(RECOVERED_TOOL_STOP_AFTER_BATCH_KEY, None)
        return reason

    def _pending_tool_node_id(self) -> str:
        return self.run.state.current_node or "tools"

    def _pending_tool_metadata(self, node_id: str) -> HistoryMetadata:
        return HistoryMetadata(
            node_id=node_id,
            run_id=self.run.id,
            synthetic=True,
            plan_internal=node_id == "plan_tools",
        )

    def _record_canceled_tool_calls(self, calls: list[ToolCall], reason: str, node_id: str) -> None:
        for call in calls:
            try:
                arguments = json.loads(call.arguments or "{}")
            except json.JSONDecodeError:
                arguments = {"_raw": call.arguments}
            observation = ToolObservation(
                tool_call_id=call.id,
                tool_name=call.name,
                arguments=arguments,
                result=ToolResult(
                    status="denied",
                    text=f"Tool execution was canceled: {reason}",
                    termination=ToolTermination(
                        kind=ToolTerminationKind.CANCELED,
                        reason=reason,
                        canceled_by="runtime",
                    ),
                ),
            )
            self.run.history.append_tool_observation(
                observation,
                metadata=self._pending_tool_metadata(node_id),
            )

    def can_resume(self) -> bool:
        return (
            not self.run.state.done
            and self.run.state.current_node is not None
            and self.run.state.current_node not in REMOVED_PLAN_NODES
            and not is_waiting_for_human(self.run.state)
        )

    def is_resume_graph(self, graph_name: str) -> bool:
        data = self.run.state.data
        return data.get(RESUME_GRAPH_KEY) == graph_name or data.get(_LEGACY_ACTIVE_GRAPH_KEY) == graph_name

    def clear_resume_graph(self, graph_name: str | None = None) -> None:
        if graph_name is None or self.is_resume_graph(graph_name):
            self.run.state.data.pop(RESUME_GRAPH_KEY, None)
            self.run.state.data.pop(_LEGACY_ACTIVE_GRAPH_KEY, None)

    def snapshot(self, *, graph_name: str = "plannable_react", graph_version: int = 1) -> RunSnapshot:
        return self._snapshot_run(self.run, graph_name=graph_name, graph_version=graph_version)

    def _snapshot_run(
        self,
        run: Run,
        *,
        graph_name: str = "plannable_react",
        graph_version: int = 1,
    ) -> RunSnapshot:
        return snapshot_run(
            run,
            graph_name=graph_name,
            graph_version=graph_version,
            graph_metadata=self._snapshot_metadata(),
            runtime_instructions=self._snapshot_runtime_instructions(),
        )

    def save_run(self, *, graph_name: str = "plannable_react", graph_version: int = 1) -> RunSnapshot:
        snapshot = self.snapshot(graph_name=graph_name, graph_version=graph_version)
        self.run_store.save(snapshot)
        self.create_run_checkpoint(kind="manual_save", snapshot=snapshot, projection_saved=True)
        return snapshot

    def checkpoint_run(
        self,
        _run: Run | None = None,
        *,
        graph_name: str = "plannable_react",
        graph_version: int = 1,
    ) -> None:
        if self.autosave:
            run = _run or self.run
            snapshot: RunSnapshot | None = None
            if isinstance(self.run_store, IncrementalRunStore):
                self.run_store.save_checkpoint(
                    run,
                    graph_name=graph_name,
                    graph_version=graph_version,
                    graph_metadata=self._snapshot_metadata(),
                    runtime_instructions=self._snapshot_runtime_instructions(),
                )
                return
            else:
                snapshot = self._snapshot_run(run, graph_name=graph_name, graph_version=graph_version)
                self.run_store.save(snapshot)
            self.create_run_checkpoint(
                kind="node_boundary",
                graph_name=graph_name,
                graph_version=graph_version,
                snapshot=snapshot,
                projection_saved=True,
            )

    def active_checkpoint_id(self) -> str:
        return self._active_checkpoint_id

    def create_run_checkpoint(
        self,
        *,
        kind: str,
        graph_name: str = "plannable_react",
        graph_version: int = 1,
        snapshot: RunSnapshot | None = None,
        projection_saved: bool = False,
        summary: str | None = None,
    ) -> RunCheckpointRecord | None:
        if not self.autosave and kind != "manual_save":
            return None
        if isinstance(self.run_store, IncrementalRunStore) and snapshot is None:
            if not projection_saved:
                self.run_store.save_checkpoint(
                    self.run,
                    graph_name=graph_name,
                    graph_version=graph_version,
                    graph_metadata=self._snapshot_metadata(),
                    runtime_instructions=self._snapshot_runtime_instructions(),
                )
            sequence = self._next_checkpoint_sequence(self.run.id)
            created_at = time.time()
            record = self.run_store.save_run_checkpoint_marker(
                self.run,
                checkpoint_id=f"{sequence:06d}-{uuid.uuid4().hex[:8]}",
                sequence=sequence,
                kind=kind,  # type: ignore[arg-type]
                graph_name=graph_name,
                graph_version=graph_version,
                graph_metadata=self._snapshot_metadata(),
                runtime_instructions=self._snapshot_runtime_instructions(),
                summary=summary if summary is not None else self._checkpoint_summary_from_run(self.run),
                created_at=created_at,
            )
            self._active_checkpoint_id = record.checkpoint_id
            return record
        snapshot = snapshot or self.snapshot(graph_name=graph_name, graph_version=graph_version)
        if not projection_saved:
            self.run_store.save(snapshot)
        sequence = self._next_checkpoint_sequence(snapshot.run_id)
        checkpoint = RunCheckpoint(
            checkpoint_id=f"{sequence:06d}-{uuid.uuid4().hex[:8]}",
            run_id=snapshot.run_id,
            sequence=sequence,
            kind=kind,
            snapshot=snapshot,
            graph_metadata=snapshot.graph.metadata,
            summary=summary if summary is not None else self._checkpoint_summary(snapshot),
        )
        self.run_store.save_run_checkpoint(checkpoint)
        self._active_checkpoint_id = checkpoint.checkpoint_id
        return RunCheckpointRecord.from_checkpoint(checkpoint)

    def _next_checkpoint_sequence(self, run_id: str) -> int:
        return self.run_store.next_run_checkpoint_sequence(run_id)

    def _checkpoint_summary(self, snapshot: RunSnapshot) -> str:
        for item in reversed(snapshot.history):
            if item.get("kind") == "message":
                content = item.get("content")
                if isinstance(content, dict) and content.get("role") == "user":
                    text = _snapshot_message_text(content)
                    if text.strip():
                        return " ".join(text.split())[:160]
        return ""

    def _checkpoint_summary_from_run(self, run: Run) -> str:
        for item in reversed(list(run.history.items())):
            if item.kind != HistoryItemKind.MESSAGE:
                continue
            content = item.content
            if content.role != "user":
                continue
            text = llm_message_text(content)
            if text.strip():
                return " ".join(text.split())[:160]
        return ""

    def _input_checkpoint_summary(self, user_input: str) -> str:
        return " ".join(user_input.split())[:160]

    def list_checkpoints(self, run_id: str | None = None) -> list[RunCheckpointRecord]:
        return self.run_store.list_run_checkpoints(run_id or self.run.id)

    def latest_turn_checkpoint(self) -> RunCheckpointRecord | None:
        for checkpoint in reversed(self.list_checkpoints()):
            if checkpoint.kind == "turn_start":
                return checkpoint
        return None

    def preview_rollback(self, checkpoint_id: str) -> RollbackPreview:
        checkpoint = self.run_store.load_run_checkpoint(self.run.id, checkpoint_id)
        mutations = self.run_store.list_workspace_mutations(self.run.id, after_sequence=checkpoint.sequence)
        return build_rollback_preview(
            checkpoint,
            mutations,
            unknown_side_effects=tuple(self._unknown_side_effects_after(checkpoint)),
        )

    def rollback(
        self,
        checkpoint_id: str,
        *,
        restore_workspace: bool = True,
        force: bool = False,
    ) -> RollbackResult:
        checkpoint = self.run_store.load_run_checkpoint(self.run.id, checkpoint_id)
        mutations = self.run_store.list_workspace_mutations(self.run.id, after_sequence=checkpoint.sequence)
        unknown_side_effects = tuple(self._unknown_side_effects_after(checkpoint))
        if restore_workspace:
            result = apply_rollback(
                checkpoint,
                mutations,
                force=force,
                unknown_side_effects=unknown_side_effects,
            )
        else:
            result = RollbackResult(
                preview=build_rollback_preview(
                    checkpoint,
                    mutations,
                    unknown_side_effects=unknown_side_effects,
                ),
                applied=True,
            )
        if not result.applied:
            return result
        rollback_snapshot = replace(checkpoint.snapshot, updated_at=time.time())
        # Like resume, rollback re-resolves instructions instead of restoring
        # the checkpoint's frozen bundle: a checkpoint may come from a previous
        # session with a different effective tool mode, and restoring its
        # bundle would reintroduce the sandbox/host misdescription load_run
        # just fixed. Running after apply_rollback also means the re-read
        # AGENTS.md reflects the restored workspace files.
        self.refresh_runtime_instructions()
        self.run = restore_run(rollback_snapshot)
        self.history = self.run.history
        self._reset_turn_notices()
        if self.subagent_registry is not None:
            # Same-run rollback: reconcile_for_run (which keys on owner run)
            # is a no-op here. What needs settling are tasks whose SPAWN was
            # rolled out of history — in the restored timeline they were
            # never started, so nothing may deliver for them. Their on-disk
            # answers are deliberately kept (nothing references them).
            self.subagent_registry.settle_tasks_not_in(self.run.id, self._history_spawned_subagent_ids())
        # The mirror hazard: a spawn that survived the rollback while its
        # completion notification did not (the registry already delivered it
        # and shed the body — it cannot be re-delivered). The lost scan points
        # the model at the on-disk answer instead of letting it idle on the
        # spawn promise.
        self._stash_lost_subagent_notice(cause="rollback")
        self.force_compact = False
        self.run_store.prune_rollback_history(checkpoint.run_id, from_sequence=checkpoint.sequence)
        self._prune_tool_outputs_after(checkpoint.run_id, created_after=checkpoint.created_at)
        self.tool_journal.prune_after(checkpoint.run_id, created_after=checkpoint.created_at)
        self.run_store.save(rollback_snapshot)
        self.create_run_checkpoint(kind="rollback_result", snapshot=rollback_snapshot, projection_saved=True)
        return result

    def _prune_tool_outputs_after(self, run_id: str, *, created_after: float) -> None:
        if self.tool_output_store is None:
            return
        try:
            records = self.tool_journal.records_for_run(run_id)
        except Exception as exc:
            logger.warning("Failed to inspect tool journal while pruning tool outputs for run %s: %s", run_id, exc)
            return
        for record in records:
            if record.created_at <= created_after or record.result is None:
                continue
            persisted = record.result.output.persisted
            full_output_path = persisted.path if persisted is not None else ""
            if not isinstance(full_output_path, str) or not full_output_path:
                continue
            try:
                self.tool_output_store.delete_output_path(run_id, full_output_path)
            except Exception as exc:
                logger.warning(
                    "Failed to prune tool output %r for run %s during rollback: %s",
                    full_output_path,
                    run_id,
                    exc,
                )

    def _unknown_side_effects_after(self, checkpoint: RunCheckpoint) -> list[str]:
        records = self.tool_journal.records_for_run(checkpoint.run_id)
        tracked_filesystem_invocations = self._tracked_filesystem_invocation_ids_after(checkpoint)
        unknown: list[str] = []
        for record in records:
            if record.created_at <= checkpoint.created_at:
                continue
            if record.status in _PRE_START_TOOL_STATUSES:
                continue
            if record.tool_name in {"write_file", "update_file"} and record.provider == "first_party":
                effect = record.result.filesystem_effect if record.result is not None else None
                if effect is not None and effect.kind == FilesystemEffectKind.TRACKING_FAILED:
                    unknown.append(record.tool_name)
                    continue
                if (
                    (
                        effect is not None
                        and effect.kind
                        in {
                            FilesystemEffectKind.TRACKED,
                            FilesystemEffectKind.MEMORY_MUTATION,
                            FilesystemEffectKind.NO_CHANGE,
                        }
                    )
                    or record.invocation_id in tracked_filesystem_invocations
                    or record.status in {ToolInvocationStatus.DENIED, ToolInvocationStatus.CANCELED}
                ):
                    continue
                unknown.append(record.tool_name)
                continue
            if record.risk in {
                RiskLevel.MANAGES_PROCESS,
                RiskLevel.RUNS_CODE,
                RiskLevel.NETWORK,
                RiskLevel.DANGEROUS,
            }:
                unknown.append(record.tool_name)
                continue
            if record.risk == RiskLevel.WRITES_FS and record.provider != "first_party":
                unknown.append(record.tool_name)
        return sorted(set(unknown))

    def _tracked_filesystem_invocation_ids_after(self, checkpoint: RunCheckpoint) -> set[str]:
        mutations = self.run_store.list_workspace_mutations(checkpoint.run_id, after_sequence=checkpoint.sequence)
        return {
            mutation.invocation_id
            for mutation in mutations
            if mutation.tool_name in {"write_file", "update_file"} and mutation.invocation_id
        }

    def list_saved_runs(self) -> list[RunSnapshot]:
        return self.run_store.list()

    def list_saved_run_records(self) -> list[SavedRunRecord]:
        return self.run_store.list_records()

    def list_resumable_run_records(self, *, limit: int) -> list[SavedRunRecord]:
        return self.run_store.list_resumable_records(tuple(self._current_workspace_keys()), limit=limit)

    def list_loadable_run_records(self) -> list[SavedRunRecord]:
        records = [
            record
            for record in self.list_saved_run_records()
            if record.status != "corrupted" and self._record_matches_current_workspace(record)
        ]
        records.sort(key=lambda record: record.updated_at, reverse=True)
        return records

    def delete_saved_run(self, run_id: str) -> None:
        self.run_store.delete(run_id)

    def prune_done_runs(self) -> int:
        count = 0
        for record in self.list_saved_run_records():
            if record.status != "done":
                continue
            self.run_store.delete(record.run_id)
            count += 1
        return count

    def load_run(self, run_id: str) -> RunSnapshot:
        snapshot = self.run_store.load(run_id)
        checkpoints = self.run_store.list_run_checkpoints(snapshot.run_id)
        snapshot = self._sync_loaded_snapshot_to_latest_rollback(snapshot, checkpoints)
        # Resume re-resolves instructions for the current host instead of
        # restoring the snapshot's frozen bundle: the effective tool mode (and
        # thus the sandbox/host guidance) comes from this process, and a frozen
        # prompt could misdescribe the actual execution environment (e.g. a
        # sandbox-mode run resumed on a backend-less host that degraded to
        # host mode). The persisted bundle stays in the snapshot for audit.
        self.refresh_runtime_instructions()
        self.run = restore_run(snapshot)
        self._reset_turn_notices()
        # Legacy snapshots may carry an active plan-review-loop state the
        # collapsed runtime cannot resume; clear it instead of trusting it.
        normalize_plan_state(self.run.state)
        self.history = self.run.history
        self.force_compact = False
        self.latest_run_used_workspace_fallback = False
        self._active_checkpoint_id = checkpoints[-1].checkpoint_id if checkpoints else ""
        self._reconcile_tool_journal_after_load()
        if self.subagent_registry is not None:
            # In-process load: tasks owned by another run can never deliver
            # here — cancel the running, shed the undrained. Tasks owned by
            # the loaded run itself stay alive (their notifications still
            # arrive), and the lost scan below must not declare them lost.
            self.subagent_registry.reconcile_for_run(self.run.id)
        self._stash_lost_subagent_notice()
        return snapshot

    def _history_spawned_subagent_ids(self) -> set[str]:
        """Task ids of the real background spawns in the current history.

        来源隔离:只认 spawn 结果里持久化的结构化 data["subagent_background"]
        ——同步 explore 的答案正文是子代理的任意散文(引用本仓库测试源码就会
        带上 spawn 行原文)、read_file/rg 读到含标记的文件、用户粘贴,都伪造
        不了结构化字段。spawn 标记在工具结果里(TOOL_RESULT,content 是
        ToolObservation),只扫 MESSAGE 会漏掉全部 spawn。
        """
        started: set[str] = set()
        for item in self.history.items():
            if item.kind != HistoryItemKind.TOOL_RESULT:
                continue
            observation = item.content
            if getattr(observation, "tool_name", "") != SUBAGENT_TOOL_NAME:
                continue
            result = getattr(observation, "result", None)
            data = getattr(result, "data", None) if result is not None else None
            spawn = data.get("subagent_background") if isinstance(data, dict) else None
            task_id = str(spawn.get("task_id") or "") if isinstance(spawn, dict) else ""
            if task_id:
                started.add(task_id)
        return started

    def _stash_lost_subagent_notice(self, *, cause: Literal["restart", "rollback"] = "restart") -> None:
        """The spawn promise ("you will be notified") can outlive the delivery.

        After a restart the registry is gone; after a rollback the registry may
        have already delivered a notification the rollback erased from history
        (``mark_notified`` shed the body — it cannot be re-delivered). Either
        way the model would idle on the promise forever. Scan the restored
        history's stable markers (started − resolved = orphans) and stash a
        one-shot notice; answers that reached disk are pointed to instead of
        declared lost.
        """
        started = self._history_spawned_subagent_ids()
        # 仍会正常送达的活任务(运行中/已完成未 drain)不算丢失。
        if self.subagent_registry is not None:
            started -= self.subagent_registry.deliverable_task_ids(self.run.id)
        if not started:
            return
        # resolved 保持宽松(所有消息 + subagent 工具结果的正文标记),与
        # started 的结构化来源不对称:过匹配只可能压掉一条通知,且 id 必须
        # 先命中真实 started 才有意义,方向安全。完成/lost 标记在 reminder
        # 消息里(MESSAGE),kill 确认在 subagent_kill 的工具结果正文里。
        resolved_texts: list[str] = []
        for item in self.history.items():
            if item.kind == HistoryItemKind.MESSAGE:
                resolved_texts.append(llm_message_text(item.content))
            elif item.kind == HistoryItemKind.TOOL_RESULT:
                observation = item.content
                if getattr(observation, "tool_name", "") not in (SUBAGENT_TOOL_NAME, SUBAGENT_KILL_TOOL_NAME):
                    continue
                result = getattr(observation, "result", None)
                text = getattr(result, "text", "") if result is not None else ""
                if text:
                    resolved_texts.append(text)
        joined = "\n".join(resolved_texts)
        resolved: set[str] = set()
        for pattern in _SUBAGENT_RESOLVED_RES:
            resolved.update(match.group(1) for match in pattern.finditer(joined))
        orphans = sorted(started - resolved)
        if not orphans:
            return
        # 措辞约束:行内 "was lost" 前缀是 _SUBAGENT_RESOLVED_RES 的稳定
        # resolution 标记,两种 cause 的措辞都必须保留它。
        if cause == "rollback":
            # 覆盖两种被回滚掉的解决路径:完成通知被回滚(不会重投)与
            # kill 确认被回滚(任务早已终止),措辞不预设是哪一种。
            preamble = (
                "Background subagent task(s) were already settled when the conversation "
                "was rolled back — no completion notification will arrive for them:"
            )
            lost_by = "was lost by the rollback"
        else:
            preamble = (
                "Background subagent task(s) did not survive the session restart — no "
                "completion notification will arrive for them:"
            )
            lost_by = "was lost by a restart"
        lines = []
        for task_id in orphans:
            if self.subagent_output_store.exists(self.run.id, f"{task_id}.md"):
                lines.append(
                    f"- subagent task '{task_id}' {lost_by}, but its completed "
                    f"answer survived: read it at {subagent_uri(task_id)} instead of waiting."
                )
            else:
                lines.append(
                    f"- subagent task '{task_id}' {lost_by} before completing; "
                    "re-spawn the exploration if it is still needed."
                )
        self._lost_subagent_notice = preamble + "\n" + "\n".join(lines)

    def _sync_loaded_snapshot_to_latest_rollback(
        self,
        snapshot: RunSnapshot,
        checkpoints: list[RunCheckpointRecord],
    ) -> RunSnapshot:
        rollback_checkpoint = next(
            (checkpoint for checkpoint in reversed(checkpoints) if checkpoint.kind == "rollback_result"),
            None,
        )
        if rollback_checkpoint is None:
            return snapshot
        rollback_snapshot = self.run_store.load_run_checkpoint(
            rollback_checkpoint.run_id,
            rollback_checkpoint.checkpoint_id,
        ).snapshot
        baseline_ids = {str(item.get("id", "")) for item in rollback_snapshot.history}
        repaired_history = [
            item
            for item in snapshot.history
            if str(item.get("id", "")) in baseline_ids or float(item.get("ts", 0.0)) >= rollback_checkpoint.created_at
        ]
        if len(repaired_history) == len(snapshot.history):
            return snapshot
        repaired = replace(snapshot, history=repaired_history, updated_at=time.time())
        self.run_store.save(repaired)
        return repaired

    def load_latest_run(self) -> RunSnapshot:
        records = [record for record in self.list_saved_run_records() if record.status != "corrupted"]
        if not records:
            raise FileNotFoundError("no saved runs")
        workspace_matches = [record for record in records if self._record_matches_current_workspace(record)]
        candidates = workspace_matches or records
        latest = max(candidates, key=lambda record: record.updated_at)
        used_fallback = not bool(workspace_matches)
        snapshot = self.load_run(latest.run_id)
        self.latest_run_used_workspace_fallback = used_fallback
        return snapshot

    @property
    def instruction_layers(self) -> tuple[PromptLayer, ...]:
        return self.instructions.layers if self.instructions is not None else ()

    def refresh_runtime_instructions(self) -> None:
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

        if not self._runtime_owned_instructions:
            return
        self.instructions = self._resolve_runtime_instructions()

    def _snapshot_runtime_instructions(self) -> InstructionBundle | None:
        if not self._runtime_owned_instructions:
            return None
        return self.instructions

    def reload_skills(self) -> None:
        """Re-scan skill directories and refresh only the skill manifest layer.

        Refreshes the registry cache and the skill manifest so newly added or
        edited skills become visible to ``/skill``, the skill tool, and the LLM's
        ``Available Skills`` list. Project, environment, memory, and shared tool
        instruction layers are intentionally kept stable for the loaded run."""

        self.skill_registry.reload()
        if not self._runtime_owned_instructions or self.instructions is None:
            return
        manifest = skill_manifest_instruction(self.skill_registry.descriptors())
        manifest_layer = manifest.to_prompt_layer() if manifest is not None else None
        layers = tuple(layer for layer in self.instructions.layers if layer.name != "instructions.skills")
        if manifest_layer is not None:
            layers = (*layers, manifest_layer)
        self.instructions = InstructionBundle(layers=layers, metadata=dict(self.instructions.metadata))

    def _resolve_runtime_instructions(self) -> InstructionBundle:
        cwd = self._instruction_cwd_path
        workspaces = self._instruction_workspaces(cwd)
        sources = runtime_instruction_sources(
            cwd=cwd,
            llm_config=self.llm_config,
            external_mcp_enabled=bool(self.mcp_server_configs),
            tool_mode=self._effective_tool_mode(),
            workspaces=workspaces,
            minimal_env=self.minimal_env,
            env_allow=self.env_allow,
            sandbox_writable=self.sandbox_writable,
            execution_tools_enabled=self._execution_tools_enabled(),
            memory_root=self._memory_root_path() if self.memory_enabled else None,
            current_project_memory_uri=(
                f"austere://memory/projects/{self._current_workspace_id()}/" if self.memory_enabled else None
            ),
            memory_initialization_error=self._memory_initialization_error,
        )
        manifest = skill_manifest_instruction(self.skill_registry.descriptors())
        if manifest is not None:
            sources = (*sources, manifest)
        # Filesystem read, git, and ask_user_question are available to the
        # planner, so their guidance is injected alongside the skill manifest.
        # Filesystem write, shell, web, and task-tool guidance is react-only —
        # those tools/actions are denied in plan mode — and is appended to the
        # react context in build_context_builders.
        sources = (*sources, *shared_first_party_tool_instruction_sources())
        return resolve_instructions(
            sources,
            metadata={"cwd": str(cwd), "workspaces": [str(path) for path in workspaces]},
        )

    def _instruction_workspaces(self, cwd: Path) -> list[Path]:
        if self._workspace_roots:
            return list(self._workspace_roots)
        return list(self._resolve_instruction_workspaces(cwd))

    def _resolve_instruction_workspaces(self, cwd: Path) -> tuple[Path, ...]:
        if self.mcp_workspace:
            workspaces = tuple(Path(path).expanduser().resolve(strict=False) for path in self.mcp_workspace)
        else:
            workspaces = (cwd.expanduser().resolve(strict=False),)
        return workspaces or (cwd.expanduser().resolve(strict=False),)

    def _memory_root_path(self) -> Path:
        if self.memory_root is not None:
            return Path(self.memory_root).expanduser().resolve(strict=False)
        return (Path.home() / ".austere" / "memory").resolve(strict=False)

    def _skills_root_path(self) -> Path:
        return (Path.home() / ".austere" / "skills").resolve(strict=False)

    def _current_workspace_id(self) -> str:
        return self._current_project_memory_id

    def _derive_project_memory_id(self, workspace: Path) -> str:
        identity = self._project_identity_path(workspace)
        return hashlib.sha256(str(identity).encode("utf-8")).hexdigest()[:16]

    def _project_identity_path(self, workspace: Path) -> Path:
        resolved = workspace.expanduser().resolve(strict=False)
        for candidate in (resolved, *resolved.parents):
            if (candidate / ".git").exists():
                return candidate.resolve(strict=False)
        return resolved

    def _bootstrap_memory_store(self) -> None:
        root = self._memory_root_path()
        try:
            (root / "global").mkdir(parents=True, exist_ok=True)
            self._write_memory_index_if_missing(
                root / "index.md",
                "# Austere Memory Index\n\n"
                "- global/: Cross-project user preferences and durable context.\n"
                "- projects/: Project-specific memory keyed by workspace id.\n",
            )
            self._write_memory_index_if_missing(
                root / "global" / "index.md",
                "# Global Memory Index\n\n"
                "- preferences.md: Durable user preferences.\n"
                "- workflows.md: Cross-project workflows.\n"
                "- profile.md: Long-lived user context.\n",
            )
            self._memory_initialization_error = None
        except OSError as exc:
            self._memory_initialization_error = exc.__class__.__name__

    def _write_memory_index_if_missing(self, path: Path, content: str) -> None:
        if path.exists():
            return
        path.write_text(content, encoding="utf-8")

    def _filesystem_readonly_roots(self) -> list[str]:
        # Skill roots sit outside the workspace (built-in ships in the package,
        # global lives under ~/.austere/skills), so expose them read-only here
        # to let read_file load a skill's bundled files. Project skills already
        # live inside the workspace, so they are not (and must not be) added —
        # that would make them unwritable.
        roots = [str(builtin_skills_root()), str(self._skills_root_path())]
        if self.tool_output_store is not None:
            roots.append(str(self.tool_output_store.output_dir(self.run.id)))
        # The plan file is readable by real path but writable only through the
        # plan-mode tools — write_file/update_file at the bare path is refused
        # here, matching the read-only austere://plans/ resource handler.
        roots.append(str(self.plan_file_store.plan_dir(self.run.id)))
        # Same deal for subagent answers: the registry's completion path is
        # the single writer, matching the read-only austere://subagent/ handler.
        roots.append(str(self.subagent_output_store.output_dir(self.run.id)))
        return roots

    def _snapshot_metadata(self) -> GraphMetadata:
        cwd = self._instruction_cwd_path
        workspaces = self._instruction_workspaces(cwd)
        return GraphMetadata(
            cwd=str(cwd.resolve(strict=False)),
            workspaces=tuple(str(path.resolve(strict=False)) for path in workspaces),
            tool_mode=self._effective_tool_mode(),
        )

    def _current_workspace_keys(self) -> list[str]:
        metadata = self._snapshot_metadata()
        if metadata.workspaces:
            return [self._normalize_workspace_key(path) for path in metadata.workspaces]
        return [self._normalize_workspace_key(metadata.cwd)]

    def _record_matches_current_workspace(self, record: SavedRunRecord) -> bool:
        current_workspaces = set(self._current_workspace_keys())
        record_workspaces = record.workspaces or ((record.workspace,) if record.workspace else ())
        return any(self._normalize_workspace_key(workspace) in current_workspaces for workspace in record_workspaces)

    def _normalize_workspace_key(self, path: str) -> str:
        return str(Path(path).expanduser().resolve(strict=False))

    def _execution_tools_enabled(self) -> bool:
        return True

    def _effective_tool_mode(self) -> str:
        return self.mcp_mode or self.tool_mode

    def _build_tool_journal(self) -> ToolInvocationJournal:
        if isinstance(self.run_store, SQLiteRunStore):
            return SQLiteToolInvocationJournal(self.run_store)
        return NullToolInvocationJournal()

    def _reconcile_tool_journal_after_load(self) -> None:
        journal = self.tool_journal or NullToolInvocationJournal()
        unknown_records = journal.mark_unknown_after_crash(self.run.id)
        terminal_records = [
            record
            for record in journal.records_for_run(self.run.id)
            if record.status
            in {
                ToolInvocationStatus.COMPLETED,
                ToolInvocationStatus.FAILED,
                ToolInvocationStatus.DENIED,
                ToolInvocationStatus.CANCELED,
                ToolInvocationStatus.UNKNOWN_AFTER_CRASH,
            }
            and record.result is not None
        ]
        recovered_records = [
            record for record in terminal_records if self._append_journal_observation_if_missing(record)
        ]
        current_pending_records = self._current_pending_recovered_records(recovered_records)
        skipped_call_ids, stop_graph = self._apply_recovered_batch_controls(current_pending_records)
        terminal_call_ids = {record.tool_call_id for record in current_pending_records} | skipped_call_ids
        if terminal_call_ids:
            self.run.state.pending_tool_calls = [
                call for call in self.run.state.pending_tool_calls if call.id not in terminal_call_ids
            ]
        if stop_graph:
            self.run.state.pending_tool_calls = []
            self.run.state.current_node = None
            self.run.state.done = True
        for record in unknown_records:
            self._record_unknown_tool_event(record)
        # A repeat load of the same stale snapshot (a crash before the first
        # post-load save, or simply load-quit-load without a turn) finds the
        # records already marked UNKNOWN_AFTER_CRASH: mark_ returns nothing
        # and they arrive through the restored path instead. They still carry
        # an unknown outcome and need the verify-before-retry notice, so fold
        # them back into the unknown set (deduped against the fresh marks).
        unknown_ids = {record.invocation_id for record in unknown_records}
        notice_unknown = list(unknown_records) + [
            record
            for record in recovered_records
            if record.status is ToolInvocationStatus.UNKNOWN_AFTER_CRASH and record.invocation_id not in unknown_ids
        ]
        restored_records = [
            record for record in recovered_records if record.status is not ToolInvocationStatus.UNKNOWN_AFTER_CRASH
        ]
        if notice_unknown or restored_records:
            notice = _recovery_notice_content(notice_unknown, restored_records)
            if self.run.state.pending_tool_calls:
                # Remaining same-batch calls execute on a direct resume and
                # their observations must chain to the assistant tool_calls
                # message — a user-role reminder cannot legally sit in
                # between. Stash it instead: the engine's tool-reminder
                # channel appends it after that batch lands
                # (_recovery_tool_reminders), or begin_turn drains it if the
                # user redirects with a new message first.
                self._recovery_notice = notice
            else:
                # Batch closed: append now so a direct resume (which never
                # passes through begin_turn) still puts the warning in front
                # of the next LLM call.
                self.run.history.append_message(
                    runtime_reminder_message([RuntimeReminder(name="crash_recovery", content=notice)]),
                    metadata=HistoryMetadata(run_id=self.run.id, runtime_reminder=True),
                )

    def _append_journal_observation_if_missing(self, record: ToolInvocationRecord) -> bool:
        if record.result is None or self._has_tool_observation_for_record(record):
            return False
        observation = ToolObservation(
            tool_call_id=record.tool_call_id,
            tool_name=record.tool_name,
            arguments=record.arguments,
            result=record.result,
            invocation_id=record.invocation_id,
            recovery=ToolRecovery(source="journal", invocation_id=record.invocation_id),
        )
        if record.node_id == "plan_tools":
            metadata = plan_internal_metadata(record.run_id, record.node_id, record.step_id)
        else:
            metadata = HistoryMetadata(
                node_id=record.node_id,
                step_id=record.step_id,
                run_id=record.run_id,
            )
        metadata = metadata.merge(HistoryMetadata(recovered_from_journal=True))
        self.run.history.append_tool_observation(observation, metadata=metadata)
        return True

    def _current_pending_recovered_records(
        self,
        recovered_records: list[ToolInvocationRecord],
    ) -> list[ToolInvocationRecord]:
        persisted_step_ids = {step.id for step in self.run.state.steps}
        pending_node_id = self._pending_tool_node_id()
        pending = list(self.run.state.pending_tool_calls)
        return [
            record
            for record in recovered_records
            if record.step_id not in persisted_step_ids
            and record.node_id == pending_node_id
            and any(self._record_matches_pending_tool_call(record, call) for call in pending)
        ]

    def _record_matches_pending_tool_call(self, record: ToolInvocationRecord, call: ToolCall) -> bool:
        return (
            record.tool_call_id == call.id
            and record.tool_name == call.name
            and record.arguments == self._tool_call_arguments(call)
        )

    def _tool_call_arguments(self, call: ToolCall) -> dict:
        try:
            return json.loads(call.arguments or "{}")
        except json.JSONDecodeError:
            return {"_raw": call.arguments}

    def _apply_recovered_batch_controls(self, terminal_records: list[ToolInvocationRecord]) -> tuple[set[str], bool]:
        """Replay journal batch/graph controls for terminal records on resume.

        Covers the terminal shapes that stop a batch on the live path: denied
        results (policy/approval/user-question), non-denied results that
        recorded ``continue_batch=False`` (``ToolResult.stop_batch`` on an ok
        or error result, e.g. ``enter_plan_mode``), and canceled records
        (a user/runtime stop mid-batch, whose live path cancels the remaining
        calls without journaling them). Without these, a crash between the
        journal write and the node-boundary autosave would resume the
        remaining same-batch calls that the live path had promised to cancel.
        """

        skipped_call_ids: set[str] = set()
        stop_graph = False
        pending = list(self.run.state.pending_tool_calls)
        pending_call_ids = {call.id for call in pending}
        terminal_call_ids = {record.tool_call_id for record in terminal_records}
        for record in sorted(terminal_records, key=lambda item: (item.node_id, item.batch_index, item.created_at)):
            if record.tool_call_id not in pending_call_ids:
                continue
            if (
                record.status in (ToolInvocationStatus.COMPLETED, ToolInvocationStatus.FAILED)
                and record.continue_batch is False
                and record.result is not None
                and record.result.status != "denied"
            ):
                if record.result.status == "ok":
                    # The enter/exit tools only mutate in-memory state; a crash
                    # between the journal write and the next node-boundary
                    # autosave loses the flag flip while journal and history
                    # keep the successful result. Replay it symmetrically so a
                    # resumed run agrees with what the model was told.
                    # write_plan/update_plan need no replay: their effect is
                    # the on-disk plan file, which survives the crash itself.
                    if record.tool_name == ENTER_PLAN_MODE_TOOL:
                        task = record.arguments.get("task")
                        if isinstance(task, str) and task.strip():
                            activate_plan_mode(self.run.state, task.strip(), entered_by="agent")
                            mark_plan_entry_used(self.run.state)
                    elif record.tool_name == EXIT_PLAN_MODE_TOOL:
                        deactivate_plan_mode(self.run.state)
                remaining = self._pending_calls_after_record(pending, record)
                for call in remaining:
                    if call.id in terminal_call_ids or call.id in skipped_call_ids:
                        continue
                    self._record_batch_stopped_call(
                        call, record.node_id, f"'{record.tool_name}' stopped the tool batch"
                    )
                    skipped_call_ids.add(call.id)
                if record.result.status == "ok" and record.tool_name == EXIT_PLAN_MODE_TOOL:
                    # The live path injects the execution reminder through the
                    # engine's tool-reminder hook; a crash that lost the batch
                    # loses the reminder with it. This branch only runs when
                    # the observation had to be restored from the journal, so
                    # re-injecting here never duplicates a live reminder. The
                    # approved file name travels on the exit result's data —
                    # the in-memory session pointer may not have survived a
                    # same-batch write_plan + exit crash window.
                    # Same reminders the live path produces through the
                    # engine's tool-reminder hook (_plan_approval_reminders +
                    # _plan_exit_task_reminders), packaged by the same carry
                    # split — plan mode was deactivated just above, so the
                    # task provider generates normally and its dedup makes
                    # the snapshot a no-op when one is still visible.
                    append_split_reminders(
                        self.run.history,
                        [
                            *self._plan_approval_reminder_content(_approved_file_from_result(record.result)),
                            *self._task_reminders(),
                        ],
                        HistoryMetadata(run_id=self.run.id, node_id=record.node_id),
                    )
                if record.continue_graph is False:
                    stop_graph = True
                break
            if record.status is ToolInvocationStatus.CANCELED:
                # A canceled record is a user/runtime stop mid-batch: the live
                # path cancels the remaining calls (_cancel_remaining) without
                # journaling them, so replay that as a batch stop. Never
                # stop_graph — a user stop leaves the run resumable, not done.
                reason = ""
                if record.result is not None and record.result.termination is not None:
                    reason = record.result.termination.reason
                reason = reason or "the tool batch was stopped by a user stop"
                remaining = self._pending_calls_after_record(pending, record)
                for call in remaining:
                    if call.id in terminal_call_ids or call.id in skipped_call_ids:
                        continue
                    self._record_batch_stopped_call(call, record.node_id, reason)
                    skipped_call_ids.add(call.id)
                break
            if record.status != ToolInvocationStatus.DENIED:
                continue
            if record.result is None or record.result.status != "denied":
                continue
            continue_batch, continue_graph = self._recovered_denial_controls(record)
            remaining = self._pending_calls_after_record(pending, record)
            remaining_to_run = [
                call for call in remaining if call.id not in terminal_call_ids and call.id not in skipped_call_ids
            ]
            if not continue_batch:
                for call in remaining_to_run:
                    self._record_skipped_after_denial_call(call, record.node_id)
                    skipped_call_ids.add(call.id)
                if not continue_graph:
                    stop_graph = True
                break
            if not continue_graph:
                if remaining_to_run:
                    self._mark_recovered_stop_after_batch(record.node_id)
                else:
                    stop_graph = True
        return skipped_call_ids, stop_graph

    def _recovered_denial_controls(self, record: ToolInvocationRecord) -> tuple[bool, bool]:
        if record.continue_batch is not None and record.continue_graph is not None:
            return record.continue_batch, record.continue_graph
        if record.approval is not None and not record.approval.approved:
            return record.approval.continue_batch, record.approval.continue_graph
        if record.policy is not None and record.policy.decision == PolicyDecision.DENY:
            return record.policy.continue_batch, record.policy.continue_graph
        if record.risk == RiskLevel.USER_INPUT and record.result is not None and record.result.status == "denied":
            return False, False
        return False, True

    def _pending_calls_after_record(self, pending: list[ToolCall], record: ToolInvocationRecord) -> list[ToolCall]:
        for index, call in enumerate(pending):
            if call.id == record.tool_call_id:
                return pending[index + 1 :]
        return [call for index, call in enumerate(pending) if index > record.batch_index]

    def _record_skipped_after_denial_call(self, call: ToolCall, node_id: str) -> None:
        try:
            arguments = json.loads(call.arguments or "{}")
        except json.JSONDecodeError:
            arguments = {"_raw": call.arguments}
        observation = ToolObservation(
            tool_call_id=call.id,
            tool_name=call.name,
            arguments=arguments,
            result=ToolResult(
                status="denied",
                text="Tool execution skipped because the current tool batch was stopped after denial.",
                termination=ToolTermination(kind=ToolTerminationKind.SKIPPED_AFTER_DENIAL),
            ),
        )
        self.run.history.append_tool_observation(
            observation,
            metadata=self._pending_tool_metadata(node_id).merge(HistoryMetadata(recovered_from_journal=True)),
        )

    def _record_batch_stopped_call(self, call: ToolCall, node_id: str, reason: str) -> None:
        """Mirror of ToolNode's live-path cancellation for a recovered batch stop."""

        try:
            arguments = json.loads(call.arguments or "{}")
        except json.JSONDecodeError:
            arguments = {"_raw": call.arguments}
        observation = ToolObservation(
            tool_call_id=call.id,
            tool_name=call.name,
            arguments=arguments,
            result=ToolResult(
                status="denied",
                text=f"Tool execution was canceled: {reason}",
                termination=ToolTermination(
                    kind=ToolTerminationKind.CANCELED,
                    reason=reason,
                    canceled_by="runtime",
                ),
            ),
        )
        self.run.history.append_tool_observation(
            observation,
            metadata=self._pending_tool_metadata(node_id).merge(HistoryMetadata(recovered_from_journal=True)),
        )

    def _mark_recovered_stop_after_batch(self, node_id: str) -> None:
        node_ids = self.run.state.data.get(RECOVERED_TOOL_STOP_AFTER_BATCH_KEY)
        if not isinstance(node_ids, list):
            node_ids = []
        if node_id not in node_ids:
            node_ids.append(node_id)
        self.run.state.data[RECOVERED_TOOL_STOP_AFTER_BATCH_KEY] = node_ids

    def _has_tool_observation_for_record(self, record: ToolInvocationRecord) -> bool:
        for item in self.run.history.items(kind=HistoryItemKind.TOOL_RESULT):
            metadata = item.metadata
            if metadata.invocation_id == record.invocation_id:
                return True
            if metadata.tool_call_id != record.tool_call_id:
                continue
            if metadata.step_id == record.step_id and metadata.node_id == record.node_id:
                return True
        return False

    def _record_unknown_tool_event(self, record: ToolInvocationRecord) -> None:
        event = Event(
            run_id=self.run.id,
            step_id="",
            node_id=record.node_id,
            kind=EventKind.TOOL_INVOCATION_UNKNOWN,
            payload={
                "name": record.tool_name,
                "tool_call_id": record.tool_call_id,
                # Only the minimal identifier (target file / command) — enough for
                # recovery to name which file may be partially written, the single
                # most important audit fact. This event is durable, and the full
                # arguments (write content, replacement strings) already live in
                # the invocation journal; copying them here would bloat the store.
                "arguments": _unknown_event_arguments(record.arguments),
                "risk": record.risk.value if record.risk is not None else "",
                "reason": "tool may have executed, but the result was not persisted before the crash",
            },
        )
        self.run.events.append(event)

    def _react_execution_instruction_layers(self) -> tuple[PromptLayer, ...]:
        """Instruction layers for tools only available in the react execution path.

        Filesystem writes, shell, web, and task tools are denied in plan mode,
        so their usage guidance must stay out of the shared
        ``instruction_layers`` (which the planner receives) and be appended to
        the react context only.
        The enter_plan_mode guidance follows the same rule: the planner never
        sees that tool, and it is only injected when the tool is registered.
        Skipped for caller-owned instruction bundles, matching runtime-owned
        instruction handling.
        """
        if not self._runtime_owned_instructions:
            return ()
        # Same criterion as the environment instruction's tool_mode line, so
        # the env facts and the shell sandbox workarounds can never disagree
        # (never _execution_sandboxed, whose backend-availability check
        # belongs to the approval review profile).
        sources = list(react_execution_tool_instruction_sources(sandboxed=self._effective_tool_mode() != "host"))
        if self.plan_mode_tool:
            sources.append(plan_mode_tool_instruction())
        return tuple(source.to_prompt_layer() for source in (*sources, *self._subagent_instruction_sources()))

    def _plan_mode_instruction_layers(self) -> tuple[PromptLayer, ...]:
        """Plan-mode-only guidance (the exit_plan_mode contract).

        Follows the react-execution-layer ownership rule: skipped for
        caller-owned instruction bundles."""
        if not self._runtime_owned_instructions:
            return ()
        sources = (exit_plan_mode_instruction(), *self._subagent_instruction_sources(planner=True))
        return tuple(source.to_prompt_layer() for source in sources)

    def _subagent_instruction_sources(self, *, planner: bool = False) -> tuple[InstructionSource, ...]:
        # The explore tool is available in BOTH react and plan mode (read-only,
        # planner-listable), so unlike the react-only sources above its
        # guidance is appended to both surfaces — always conditional on the
        # tool actually being registered (capability honesty: a subagent's own
        # runtime has no spawn tool and never sees this).
        if self.subagent_executor is None:
            return ()
        # Background bullets (parallel fan-out / the austere://subagent/
        # re-read) follow the registry, not the executor: a sync-only surface
        # must not describe notifications it cannot send. The planner variant
        # additionally omits the subagent_kill sentence — that tool is
        # planner-unlisted, and guidance must not point at it there.
        return (subagent_tool_instruction(background=self.subagent_registry is not None, planner=planner),)

    def build_context_builders(self) -> tuple[ContextBuilder, AdaptiveHistoryBuilder]:
        counter = TiktokenCounter()
        # The plan-mode-only tools (write_plan/update_plan/exit_plan_mode) are
        # registered with the provider (plan mode must always have its drafting
        # surface and its exit) but only the plan-mode surface may list them.
        react_tools = [tool for tool in self.executor.llm_tools() if tool.name not in PLAN_MODE_ONLY_TOOLS]
        react_context = AdaptiveHistoryBuilder(
            token_budget=self.token_budget,
            token_counter=counter,
            compact_threshold=self.compact_threshold,
            prompt_profile=react_profile(),
            instruction_layers=(*self.instruction_layers, *self._react_execution_instruction_layers()),
            tools=react_tools,
        )
        plan_context = AdaptiveHistoryBuilder(
            token_budget=self.token_budget,
            token_counter=counter,
            compact_threshold=self.compact_threshold,
            prompt_profile=planner_profile(),
            instruction_layers=(*self.instruction_layers, *self._plan_mode_instruction_layers()),
            tools=planner_llm_tools(self.executor.provider),
        )
        llm_context = PlanModeSwitchBuilder(
            lambda: is_plan_active(self.run.state),
            plan=plan_context,
            react=react_context,
        )
        compact_context = AdaptiveHistoryBuilder(
            token_budget=self.token_budget,
            token_counter=counter,
            compact_threshold=self.compact_threshold,
            prompt_profile=compact_profile(),
        )
        return llm_context, compact_context


def _approved_file_from_result(result: ToolResult | None) -> str:
    data = result.data if result is not None else None
    name = data.get("approved_file") if isinstance(data, dict) else ""
    return name if isinstance(name, str) else ""


def _recovery_notice_content(
    unknown_records: list[ToolInvocationRecord],
    restored_records: list[ToolInvocationRecord],
) -> str:
    parts = ["This run was restored after an unexpected shutdown."]
    if unknown_records:
        names = ", ".join(sorted({record.tool_name for record in unknown_records}))
        count = len(unknown_records)
        calls = "call has an unknown outcome" if count == 1 else "calls have unknown outcomes"
        parts.append(
            f"{count} tool {calls} ({names}): each may or may not have "
            "executed, so verify the actual state (e.g. git_status, "
            "read_file) before retrying them or building on their results."
        )
    if restored_records:
        count = len(restored_records)
        results = "result was" if count == 1 else "results were"
        parts.append(f"{count} tool {results} restored from the invocation journal and can be trusted.")
    return " ".join(parts)


def _unknown_event_arguments(arguments: dict) -> dict:
    """Minimal identifying args for the durable unknown-after-crash event.

    Returns only the target file or a normalized/truncated command — never the
    large payloads (write ``content``, ``old_string``/``new_string``) that
    already live in the invocation journal. Keeps the persisted event small.
    """
    file_path = arguments.get("file_path")
    if isinstance(file_path, str) and file_path:
        return {"file_path": file_path}
    command = arguments.get("command")
    if isinstance(command, str) and command.strip():
        return {"command": " ".join(command.split())[:80]}
    return {}


def _snapshot_message_text(content: dict) -> str:
    raw_content = content.get("content")
    if isinstance(raw_content, str):
        return raw_content
    if not isinstance(raw_content, list):
        return ""
    parts: list[str] = []
    for block in raw_content:
        if isinstance(block, dict) and block.get("type") == "text":
            text = block.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "\n".join(parts)
