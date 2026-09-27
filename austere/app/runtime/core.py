"""AgentRuntimeV2 facade：字段、第一段装配（__post_init__）与跨簇编排。

职责子模块（同包）：assembly（start/close 第二段装配）、reminders、
recovery（journal 崩溃恢复）、persistence（快照/检查点/存档）、rollback、
instructions（指令/记忆/技能）、compaction（手动 /compact）、shared（常量）。
子模块以自由函数承载实现，状态全部留在本 dataclass 上；这里保留
回合生命周期、`load_run`/`rollback` 有序编排器，以及公共名与测试触碰
私有名的薄委托。跨簇内部调用凡目标名保留为委托（如
`create_run_checkpoint`/`snapshot`）一律走实例方法，保证测试的实例级
shadow（见 test_runtime_reminders 对 `create_run_checkpoint` 的属性赋值）
能拦截；未保留委托的 helper 直调模块自由函数，测试要拦截它们应
monkeypatch 所在模块。外部导入面见包 `__init__`。
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

from austere.app.attachments import AttachmentInput, ingest_user_attachments
from austere.app.model_selection import model_source_id
from austere.app.runtime import assembly as assembly_mod
from austere.app.runtime import compaction as compaction_mod
from austere.app.runtime import instructions as instructions_mod
from austere.app.runtime import persistence as persistence_mod
from austere.app.runtime import rollback as rollback_mod
from austere.app.runtime import task_control as task_control_mod
from austere.app.runtime.recovery import build_tool_journal, reconcile_tool_journal_after_load
from austere.app.runtime.reminders import (
    append_runtime_reminders,
    build_background_completion_reminder,
    build_subagent_completion_reminder,
    emit_reminder_display_events,
    ensure_plan_state_reminder,
)
from austere.app.runtime.reminders import (
    register_builtin_providers as register_builtin_reminder_providers,
)
from austere.app.runtime.scheduled_reminders import (
    has_pending_scheduled_reminders,
    mark_scheduled_reminders,
    peek_scheduled_reminders,
)
from austere.app.runtime.shared import (
    _LEGACY_ACTIVE_GRAPH_KEY,
    REMOVED_PLAN_NODES,
    RESUME_GRAPH_KEY,
)
from austere.core.context import (
    RuntimeReminder,
    RuntimeReminderProvider,
    ToolReminderProvider,
    append_split_reminders,
    collect_runtime_reminders,
    collect_tool_reminders,
)
from austere.core.context.builders.adaptive import AdaptiveHistoryBuilder
from austere.core.context.builders.base import ContextBuilder
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.context.history_store import HistoryStore
from austere.core.instructions import (
    InstructionBundle,
    InstructionSource,
)
from austere.core.llm import ModelRouter
from austere.core.orchestration.nodes.context_gate_node import COMPACT_COMPLETED_KEY
from austere.core.persistence import (
    GraphMetadata,
    PlanFileStore,
    RunCheckpointRecord,
    RunSnapshot,
    RunStore,
    SavedRunRecord,
    SQLiteRunStore,
    SubagentOutputStore,
    ToolOutputStore,
    restore_run,
)
from austere.core.persistence.web_pages import WebPageStore
from austere.core.prompts.model import PromptLayer, PromptProfile
from austere.core.prompts.profiles import RESERVED_PROFILE_NAMES, contract_layer_violations
from austere.core.resources import AustereResourceResolver
from austere.core.runtime.event import Event
from austere.core.runtime.human import (
    clear_human_state,
    is_awaiting_human,
    is_waiting_for_human,
    mark_human_input_ready,
)
from austere.core.runtime.interrupts import InterruptStateKey
from austere.core.runtime.plan import (
    activate_plan_mode,
    clear_plan_entry_used,
    deactivate_plan_mode,
    is_plan_active,
    normalize_plan_state,
)
from austere.core.runtime.rollback import RollbackPreview, RollbackResult, apply_rollback, build_rollback_preview
from austere.core.runtime.run import Run
from austere.core.runtime.tool_recovery import RECOVERED_TOOL_STOP_AFTER_BATCH_KEY
from austere.core.skills import SkillRegistry, builtin_skills_root
from austere.core.tools.assembly.instructions import TASK_TOOL_NAMES
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.provider import RiskLevel, ToolProvider
from austere.core.tools.contracts.result import (
    ToolResult,
    ToolTermination,
    ToolTerminationKind,
)
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.journal import (
    ToolInvocationJournal,
)
from austere.core.tools.flow.policy import PolicySet, build_default_tool_policy
from austere.core.tools.flow.safety_review import (
    CommandSafetyReviewer,
)
from austere.core.tools.implementations.reminder import ReminderRegistry
from austere.core.tools.implementations.reminder.registry import REMINDER_STATE_KEY, invalidate_reminders
from austere.core.tools.implementations.shell import background as shell_background
from austere.core.tools.implementations.shell import execution_tool_name
from austere.core.tools.implementations.shell.bash_prefix_approval import (
    BashApprovalPrefixStore,
    derive_bash_approval_pattern,
)
from austere.core.tools.implementations.subagent import (
    SubagentExecutor,
    SubagentTaskRegistry,
)
from austere.core.tools.providers import (
    MCPServerConfig,
    ToolSelection,
)

_DEFAULT_CANCEL_REASON = "interrupted before execution"


@dataclass
class AgentRuntimeV2:
    llm_config: dict
    model_provider_alias: str = field(default="", kw_only=True)
    discard_unknown_reasoning: bool = field(init=False, default=False)
    tool_mode: str = "host"
    mcp_mode: str | None = None
    mcp_workspace: list[str] | None = None
    max_auto_steps: int | None = None
    token_budget: int = 200000
    # Matches app.config.DEFAULT_COMPACT_THRESHOLD (the CLI always resolves and
    # passes an explicit value; this default covers direct embedding).
    compact_threshold: float = 0.9
    # LLM retry backoff schedule (the `retry_delays` runtime knob); the length
    # is the retry budget. None = the built-in schedule in austere.core.llm.retry.
    retry_delays: tuple[float, ...] | None = None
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
    # Resident prompt profile for the main surface. "react" is the
    # interactive engineering assistant; "explorer" is the read-only
    # exploration subagent (see prompts/profiles.explorer_profile). A
    # PromptProfile object is a custom (user-persona) main surface built by
    # prompts/profiles.custom_profile: the persona keeps Austere's base
    # interactive-agent identity, replaces the react role+safety layers, and
    # keeps the other framework contracts — which the constructor enforces as
    # whole layers, exactly once (see _validate_prompt_profile), so any
    # hand-built profile must carry them as the factory emits them. Plan mode
    # adds a runtime reminder without switching this resident identity.
    prompt_profile: Literal["react", "explorer"] | PromptProfile = "react"
    instructions: InstructionBundle | None = None
    instruction_cwd: str | Path | None = None
    autosave: bool = False
    run_store_path: str | Path = field(default_factory=lambda: Path.home() / ".austere")
    memory_enabled: bool = True
    memory_root: str | Path | None = None
    # Skills surface: gates the skill tool registration AND the Available
    # Skills manifest layer together (same-birth-same-death — a manifest
    # without the tool, or the tool without the manifest, would each be a
    # capability lie). Subagent runtimes disable it: skill bodies routinely
    # instruct write/execute actions a read-only surface cannot perform.
    skills_enabled: bool = True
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
    web_fetch_llm_config: dict | Callable[[], dict | None] | None = None
    web_fetch_timeout: float | None = None
    web_page_store: WebPageStore = field(init=False)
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
    # Only enabled by a frontend that consumes idle reminder wakeups.
    reminder_tools: bool = False
    # Concurrency cap for background spawns; a spawn over the cap returns an
    # error tool result (no queueing). Overridable via setting.json subagent
    # section (see app/subagent.py defaults).
    subagent_max_concurrent: int = 8
    # Strict git scope for unattended runtimes: escalate when the discovered
    # repository root lies outside the workspace (see GitToolset).
    git_confine_to_workspace: bool = False
    # Whether read_file may deliver image files as vision input. Gated twice:
    # this flag wires the capability closure at assembly time, and the closure
    # itself reports the resolved model capability vision=True at call time —
    # so the gate follows the live LLM instance, not a captured snapshot.
    # Subagent runtimes set False: their image artifacts could never reach the
    # parent's context, and the explorer model has no declared vision.
    tool_vision: bool = True
    # PolicySet is built eagerly so the frontend can share it (e.g. Shift+Tab
    # cycling `policy.approval_mode` must update the same instance the
    # ToolExecutor consults).
    policy: PolicySet = field(default_factory=build_default_tool_policy)

    run: Run = field(init=False)
    history: HistoryStore = field(init=False)
    model_router: ModelRouter = field(init=False, default=None)
    _llm: object = field(init=False, default=None)
    _retired_llms: list[object] = field(init=False, default_factory=list, repr=False)
    provider: ToolProvider = field(init=False, default=None)
    executor: ToolExecutor = field(init=False, default=None)
    approval_callback: object = field(init=False, default=None)
    _safety_reviewer: CommandSafetyReviewer | None = field(init=False, default=None)
    bash_approval_prefix_store: BashApprovalPrefixStore = field(init=False)
    tool_output_store: ToolOutputStore | None = field(init=False, default=None)
    plan_file_store: PlanFileStore = field(init=False)
    subagent_output_store: SubagentOutputStore = field(init=False)
    subagent_registry: SubagentTaskRegistry | None = field(init=False, default=None)
    reminder_registry: ReminderRegistry | None = field(init=False, default=None)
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
    # User-initiated background-task kills awaiting their reminder. Keyed by
    # (kind, task_id) so a settling→killed retry stays one notice.
    _user_kill_notices: dict[tuple[str, str], task_control_mod.UserKillNotice] = field(init=False, default_factory=dict)

    def __post_init__(self) -> None:
        self._validate_prompt_profile()
        self._validate_explorer_surface()
        self._instruction_cwd_path = (
            (Path(self.instruction_cwd) if self.instruction_cwd is not None else Path.cwd())
            .expanduser()
            .resolve(strict=False)
        )
        self._workspace_roots = instructions_mod.resolve_instruction_workspaces(self, self._instruction_cwd_path)
        self._current_project_memory_id = instructions_mod.derive_project_memory_id(self._workspace_roots[0])
        self.bash_approval_prefix_store = BashApprovalPrefixStore(self._instruction_cwd_path)
        self.bash_approval_prefix_store.install_into_policy(self.policy)
        if self.memory_enabled:
            instructions_mod.bootstrap_memory_store(self)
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
        self.web_page_store = WebPageStore(
            self.run_store.runs_root if isinstance(self.run_store, SQLiteRunStore) else None
        )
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
            self.tool_journal = build_tool_journal(self)
        self.run = self._new_run()
        self.history = self.run.history
        if self.reminder_tools:
            self.reminder_registry = ReminderRegistry(lambda: self.run.state.data)
        self.resource_resolver = AustereResourceResolver.for_runtime(
            tool_output_store=self.tool_output_store,
            web_page_store=self.web_page_store,
            current_run_id=lambda: self.run.id,
            memory_root=instructions_mod.memory_root_path(self) if self.memory_enabled else None,
            current_workspace_id=self._current_workspace_id if self.memory_enabled else None,
            plan_file_store=self.plan_file_store,
            subagent_output_store=self.subagent_output_store,
            skill_registry=self.skill_registry if self.skills_enabled else None,
        )
        register_builtin_reminder_providers(self)

    @staticmethod
    def _new_history() -> HistoryStore:
        return HistoryStore()

    @classmethod
    def _new_run(cls) -> Run:
        return Run(id=str(uuid.uuid4()), history=cls._new_history())

    # --- 装配（实现在 assembly.py） ---

    async def start(self, approval_callback, user_question_callback=None) -> None:
        await assembly_mod.start(self, approval_callback, user_question_callback)

    def _build_safety_reviewer(self) -> CommandSafetyReviewer:
        return assembly_mod.build_safety_reviewer(self)

    def remember_bash_approval_prefix(self, invocation: ToolInvocation) -> str:
        pattern = derive_bash_approval_pattern(invocation.arguments)
        saved = self.bash_approval_prefix_store.add(pattern)
        self.bash_approval_prefix_store.install_into_policy(self.policy)
        return saved

    async def kill_background_task(self, kind: str, task_id: str) -> task_control_mod.UserKillCommandOutcome:
        """User-initiated kill: terminate + stash the notice in one call."""
        return await task_control_mod.kill_background_task(self, kind, task_id)

    async def close(self) -> None:
        await assembly_mod.close(self)

    def _reset_turn_notices(self) -> None:
        # The one-shot notices describe the run they were stashed for; every
        # entry point that replaces self.run must drop them or the next
        # begin_turn would inject another run's warning.
        self._interrupt_notice = None
        self._recovery_notice = None
        self._lost_subagent_notice = None
        self._user_kill_notices.clear()

    def clear_history(self) -> None:
        if self.reminder_registry is not None:
            self.reminder_registry.reset()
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
        self.create_run_checkpoint(kind="turn_start", summary=persistence_mod.input_checkpoint_summary(user_input))
        user_message = ingest_user_attachments(user_input, attachments, self.run.artifacts)
        self.history.append_message(user_message)
        append_runtime_reminders(self, on_event=on_event)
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
        nothing is pending (already drained elsewhere), so a stale doorbell
        never produces an empty turn whose history would end without a
        user-role message. Both bash and subagent completions can wake a
        planning session. The user-kill mailbox is the
        third wake source (the kill suppressed a completion the agent may be
        idle-waiting on); it is drained by the trailing
        append_runtime_reminders pass, which runs after the checkpoint — a
        checkpoint failure raises first and keeps the notice stashed.

        Peek → checkpoint → append → mark, in that order: the checkpoint write
        can fail (real store I/O, no internal catch), and a failure must not
        consume the notification — marking only after the notice is in history
        keeps the exit deliverable by a later channel. The whole sequence is
        synchronous (no await), and nothing else drains while no turn is
        active, so peek/mark cannot race.
        """
        bash_pending = shell_background.pending_exit_notifications(self.run.id)
        subagent_pending = (
            self.subagent_registry.pending_completion_notifications(self.run.id)
            if self.subagent_registry is not None
            else ()
        )
        if (
            not bash_pending
            and not subagent_pending
            and not self._user_kill_notices
            and not has_pending_scheduled_reminders(self)
        ):
            return None
        self._cancel_pending_tool_calls_before_new_input()
        self.run.state.data.pop(COMPACT_COMPLETED_KEY, None)
        awaiting_human = is_awaiting_human(self.run.state)
        self.clear_resume_graph()
        self.create_run_checkpoint(kind="turn_start", summary="[background completion wake]")
        reminders: tuple[RuntimeReminder, ...] = ()
        if bash_pending:
            reminders += build_background_completion_reminder(bash_pending)
        if subagent_pending:
            reminders += build_subagent_completion_reminder(self, subagent_pending)
        reminders += peek_scheduled_reminders(self)
        append_split_reminders(self.history, reminders, HistoryMetadata(run_id=self.run.id))
        mark_scheduled_reminders(self)
        if bash_pending:
            shell_background.mark_exit_notified([entry.task_id for entry in bash_pending])
        if subagent_pending:
            self.subagent_registry.mark_notified([entry.task_id for entry in subagent_pending])
        # Display emission strictly after append+mark: a checkpoint failure
        # above never shows a bubble for an unconsumed notification, and a
        # shown bubble always means the model-side notice is established.
        emit_reminder_display_events(self, reminders, on_event)
        # Remaining providers (recovery/interrupt notices, task snapshot); the
        # background provider sees the marked tasks and contributes nothing.
        append_runtime_reminders(self, on_event=on_event)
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

    # --- 手动压缩（实现在 compaction.py） ---

    def begin_manual_compact(self) -> Run:
        return compaction_mod.begin_manual_compact(self)

    def _manual_compact_input_boundary(self) -> None:
        compaction_mod.manual_compact_input_boundary(self)

    def begin_plan_turn(
        self,
        user_input: str,
        *,
        attachments: Sequence[AttachmentInput] | None = None,
        on_event: Callable[[Event], None] | None = None,
    ) -> Run:
        """User-initiated plan-mode entry: flip the flag, then an ordinary turn.

        The user message is plain history; the normal begin-turn reminder
        projects the plan state without replacing the resident prompt.
        """
        if self.prompt_profile == "explorer":
            raise ValueError("explorer runtimes cannot enter plan mode")
        activate_plan_mode(self.run.state, user_input, entered_by="user")
        return self.begin_turn(user_input, attachments=attachments, on_event=on_event)

    def exit_plan_mode(self) -> bool:
        """Explicit user exit (bare ``/plan``). Returns False when not active."""
        if not is_plan_active(self.run.state):
            return False
        deactivate_plan_mode(self.run.state)
        ensure_plan_state_reminder(self)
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
            # Consumed by reminders.interrupt_reminders at the next begin_turn. A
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

    # --- 持久化：快照/检查点/存档列表（实现在 persistence.py；公共名保留
    # --- 为薄委托，跨簇内部调用一律走这些实例方法） ---

    def snapshot(self, *, graph_name: str = "plannable_react", graph_version: int = 1) -> RunSnapshot:
        return persistence_mod.snapshot(self, graph_name=graph_name, graph_version=graph_version)

    def save_run(self, *, graph_name: str = "plannable_react", graph_version: int = 1) -> RunSnapshot:
        return persistence_mod.save_run(self, graph_name=graph_name, graph_version=graph_version)

    def checkpoint_run(
        self,
        _run: Run | None = None,
        *,
        graph_name: str = "plannable_react",
        graph_version: int = 1,
    ) -> None:
        persistence_mod.checkpoint_run(self, _run, graph_name=graph_name, graph_version=graph_version)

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
        return persistence_mod.create_run_checkpoint(
            self,
            kind=kind,
            graph_name=graph_name,
            graph_version=graph_version,
            snapshot=snapshot,
            projection_saved=projection_saved,
            summary=summary,
        )

    def list_checkpoints(self, run_id: str | None = None) -> list[RunCheckpointRecord]:
        return persistence_mod.list_checkpoints(self, run_id)

    def latest_turn_checkpoint(self) -> RunCheckpointRecord | None:
        return persistence_mod.latest_turn_checkpoint(self)

    def list_saved_runs(self) -> list[RunSnapshot]:
        return persistence_mod.list_saved_runs(self)

    def list_saved_run_records(self) -> list[SavedRunRecord]:
        return persistence_mod.list_saved_run_records(self)

    def list_resumable_run_records(self, *, limit: int) -> list[SavedRunRecord]:
        return persistence_mod.list_resumable_run_records(self, limit=limit)

    def list_loadable_run_records(self) -> list[SavedRunRecord]:
        return persistence_mod.list_loadable_run_records(self)

    def delete_saved_run(self, run_id: str) -> None:
        persistence_mod.delete_saved_run(self, run_id)

    def prune_done_runs(self) -> int:
        return persistence_mod.prune_done_runs(self)

    def load_latest_run(self) -> RunSnapshot:
        return persistence_mod.load_latest_run(self)

    def preview_rollback(self, checkpoint_id: str) -> RollbackPreview:
        checkpoint = self.run_store.load_run_checkpoint(self.run.id, checkpoint_id)
        mutations = self.run_store.list_workspace_mutations(self.run.id, after_sequence=checkpoint.sequence)
        return build_rollback_preview(
            checkpoint,
            mutations,
            unknown_side_effects=tuple(rollback_mod.unknown_side_effects_after(self, checkpoint)),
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
        unknown_side_effects = tuple(rollback_mod.unknown_side_effects_after(self, checkpoint))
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
        if self.reminder_registry is not None:
            self.reminder_registry.reset()
        invalidate_reminders(self.run.state.data, reason="rollback")
        if REMINDER_STATE_KEY in self.run.state.data:
            # Preserve unrelated snapshot fields, but persist the invalidated ledger.
            rollback_snapshot = replace(rollback_snapshot, state=self.snapshot().state)
        self.history = self.run.history
        self._reset_turn_notices()
        if self.subagent_registry is not None:
            # Same-run rollback: reconcile_for_run (which keys on owner run)
            # is a no-op here. What needs settling are tasks whose SPAWN was
            # rolled out of history — in the restored timeline they were
            # never started, so nothing may deliver for them. Their on-disk
            # answers are deliberately kept (nothing references them).
            self.subagent_registry.settle_tasks_not_in(self.run.id, rollback_mod.history_spawned_subagent_ids(self))
        # The mirror hazard: a spawn that survived the rollback while its
        # completion notification did not (the registry already delivered it
        # and shed the body — it cannot be re-delivered). The lost scan points
        # the model at the on-disk answer instead of letting it idle on the
        # spawn promise.
        self._stash_lost_subagent_notice(cause="rollback")
        self.force_compact = False
        self.run_store.prune_rollback_history(checkpoint.run_id, from_sequence=checkpoint.sequence)
        rollback_mod.prune_tool_outputs_after(self, checkpoint.run_id, created_after=checkpoint.created_at)
        self.tool_journal.prune_after(checkpoint.run_id, created_after=checkpoint.created_at)
        self.run_store.save(rollback_snapshot)
        self.create_run_checkpoint(kind="rollback_result", snapshot=rollback_snapshot, projection_saved=True)
        return result

    def load_run(self, run_id: str) -> RunSnapshot:
        snapshot = self.run_store.load(run_id)
        checkpoints = self.run_store.list_run_checkpoints(snapshot.run_id)
        snapshot = persistence_mod.sync_loaded_snapshot_to_latest_rollback(self, snapshot, checkpoints)
        # Resume re-resolves instructions for the current host instead of
        # restoring the snapshot's frozen bundle: the effective tool mode (and
        # thus the sandbox/host guidance) comes from this process, and a frozen
        # prompt could misdescribe the actual execution environment (e.g. a
        # sandbox-mode run resumed on a backend-less host that degraded to
        # host mode). The persisted bundle stays in the snapshot for audit.
        self.refresh_runtime_instructions()
        self.run = restore_run(snapshot)
        if self.reminder_registry is not None:
            self.reminder_registry.reset()
        invalidate_reminders(self.run.state.data, reason="restart")
        self._reset_turn_notices()
        # Legacy snapshots may carry an active plan-review-loop state the
        # collapsed runtime cannot resume; clear it instead of trusting it.
        normalize_plan_state(self.run.state)
        self.history = self.run.history
        self.force_compact = False
        self.latest_run_used_workspace_fallback = False
        self._active_checkpoint_id = checkpoints[-1].checkpoint_id if checkpoints else ""
        reconcile_tool_journal_after_load(self)
        if self.subagent_registry is not None:
            # In-process load: tasks owned by another run can never deliver
            # here — cancel the running, shed the undrained. Tasks owned by
            # the loaded run itself stay alive (their notifications still
            # arrive), and the lost scan below must not declare them lost.
            self.subagent_registry.reconcile_for_run(self.run.id)
        self._stash_lost_subagent_notice()
        return snapshot

    def _stash_lost_subagent_notice(self, *, cause: Literal["restart", "rollback"] = "restart") -> None:
        rollback_mod.stash_lost_subagent_notice(self, cause=cause)

    # --- 指令/记忆/技能（实现在 instructions.py；此处保留公共名与测试
    # --- 依赖的私有名作薄委托，跨簇内部调用一律走这些实例方法） ---

    @property
    def instruction_layers(self) -> tuple[PromptLayer, ...]:
        return self.instructions.layers if self.instructions is not None else ()

    def refresh_runtime_instructions(self) -> None:
        instructions_mod.refresh_runtime_instructions(self)

    def reload_skills(self) -> None:
        instructions_mod.reload_skills(self)

    def build_context_builders(self) -> tuple[ContextBuilder, AdaptiveHistoryBuilder]:
        return instructions_mod.build_context_builders(self)

    def _resolve_runtime_instructions(self) -> InstructionBundle:
        return instructions_mod.resolve_runtime_instructions(self)

    def _skills_root_path(self) -> Path:
        return instructions_mod.skills_root_path()

    def _current_workspace_id(self) -> str:
        return instructions_mod.current_workspace_id(self)

    def _filesystem_readonly_roots(self) -> list[str]:
        return instructions_mod.filesystem_readonly_roots(self)

    def _subagent_instruction_sources(self) -> tuple[InstructionSource, ...]:
        return instructions_mod.subagent_instruction_sources(self)

    def _snapshot_metadata(self) -> GraphMetadata:
        return instructions_mod.snapshot_metadata(self)

    def _validate_prompt_profile(self) -> None:
        """Reject custom profile objects that shadow a reserved profile name
        or drop the framework contract layers.

        The runtime-side gate of the reserved-name double gate (the settings
        parser is the other): SDK text and directly constructed runtimes never
        pass through settings validation. Framework stage names stay reserved;
        an "explorer" object must not wear the explorer name while skipping
        `_validate_explorer_surface`'s read-only requirements.

        The layer check enforces structurally what the field's type only
        describes: a custom main surface is custom in its persona, and the
        framework contract layers must reach the model verbatim, exactly once.
        Checking whole layers (not just their names) is what makes that a
        guarantee — a same-named layer carrying other text, another role, or
        another priority would leave the runtime's own protocols undeclared
        while looking well-formed. What the gate does NOT do is police the rest
        of the profile: extra layers are no more constrained than the persona
        text itself, which replaces the react safety layer by design. Same
        fail-instead-of-degrade posture as `_validate_explorer_surface`."""
        if not isinstance(self.prompt_profile, PromptProfile):
            return
        if self.prompt_profile.name in RESERVED_PROFILE_NAMES:
            raise ValueError(
                f"custom prompt_profile name {self.prompt_profile.name!r} is reserved; "
                f"reserved names: {sorted(RESERVED_PROFILE_NAMES)}"
            )
        violations = contract_layer_violations(self.prompt_profile)
        if violations:
            raise ValueError(
                f"custom prompt_profile {self.prompt_profile.name!r} does not carry framework contract layers "
                f"{list(violations)} verbatim exactly once (missing, altered, or duplicated); "
                f"build it with austere.core.prompts.profiles.custom_profile"
            )

    def _validate_explorer_surface(self) -> None:
        """Fail closed on prompt/surface contradictions, at the constructor.

        The explorer profile claims a read-only, spawnless surface. Risk
        subsetting alone cannot honor that claim: skill/task tools are SAFE
        and bash_output is READS_FS. Assembly omits plan tools structurally;
        requiring plan_mode_tool=False also rejects an entry configuration
        that contradicts this profile instead of silently ignoring it.
        Enforced here — not only in the headless factory — so directly
        constructed runtimes honor the same configuration contract. Same
        fail-instead-of-degrade posture as an explicit ``--tool-mode
        sandbox`` without a backend."""
        if self.prompt_profile != "explorer":
            return
        problems: list[str] = []
        selection = self.tool_selection
        if (
            selection is None
            or selection.allow_risks is None
            or not selection.allow_risks <= {RiskLevel.SAFE, RiskLevel.READS_FS}
        ):
            problems.append("a tool_selection whose allow_risks is a subset of {SAFE, READS_FS}")
        else:
            stray = [
                name
                for name, risk in (
                    ("bash_output", RiskLevel.READS_FS),
                    *((task_name, RiskLevel.SAFE) for task_name in sorted(TASK_TOOL_NAMES)),
                )
                if selection.allows_name_risk(name, risk)
            ]
            if stray:
                problems.append(f"a tool_selection that removes {', '.join(stray)}")
        if self.plan_mode_tool:
            problems.append("plan_mode_tool=False (plan entry contradicts the explorer profile)")
        if self.memory_enabled:
            problems.append("memory_enabled=False")
        if self.skills_enabled:
            problems.append("skills_enabled=False")
        if self.subagent_executor is not None:
            problems.append("no subagent_executor (nesting stays structurally capped)")
        if self.tool_vision:
            problems.append("tool_vision=False (image artifacts cannot reach the parent's context)")
        if self.reminder_tools:
            problems.append("reminder_tools=False (explorers cannot schedule reminders)")
        if problems:
            raise ValueError(
                "prompt_profile='explorer' claims a read-only, spawnless surface and requires: " + "; ".join(problems)
            )

    def model_source(self) -> str:
        config = dict(self.llm_config)
        config["model_name"] = getattr(self._llm, "model_name", None) or config.get("model_name", "")
        return model_source_id(config, self.model_provider_alias)

    def _model_vision_enabled(self) -> bool:
        # read_file's vision gate: only an explicit resolved vision=True opens
        # it. None (the chat-completions default, e.g. DeepSeek) stays closed —
        # fail-closed beats a whole-request provider rejection after the model
        # already spent a turn reading the image.
        return getattr(getattr(self._llm, "capabilities", None), "vision", None) is True

    def _execution_tools_enabled(self) -> bool:
        # Predicted from the static selection (bash/shell register with
        # RUNS_CODE and FilteredToolProvider filters on static risk), so the
        # environment instruction's shell facts follow the actual listing —
        # a read-only tool_selection surface must not describe a shell
        # environment it cannot touch. Callable before start(): needs no
        # executor, matching the __post_init__ bundle-resolve timing.
        if self.tool_selection is None or self.tool_selection.is_empty():
            return True
        return self.tool_selection.allows_name_risk(execution_tool_name(), RiskLevel.RUNS_CODE)

    def _effective_tool_mode(self) -> str:
        return self.mcp_mode or self.tool_mode
