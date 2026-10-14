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
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Literal

from austere.app.attachments import AttachmentInput, ingest_user_attachments
from austere.app.model_selection import model_source_id
from austere.app.runtime import assembly as assembly_mod
from austere.app.runtime import compaction as compaction_mod
from austere.app.runtime import instructions as instructions_mod
from austere.app.runtime import persistence as persistence_mod
from austere.app.runtime import rollback as rollback_mod
from austere.app.runtime import rollback_recovery as rollback_recovery_mod
from austere.app.runtime import task_control as task_control_mod
from austere.app.runtime.notices import TurnNotices
from austere.app.runtime.options import RuntimeOptions
from austere.app.runtime.recovery import build_tool_journal, reconcile_tool_journal_after_load
from austere.app.runtime.reminders import (
    collect_tool_batch_reminders,
    ensure_plan_state_reminder,
    inject_turn_reminders,
)
from austere.app.runtime.reminders import (
    register_builtin_providers as register_builtin_reminder_providers,
)
from austere.app.runtime.shared import (
    _LEGACY_ACTIVE_GRAPH_KEY,
    REMOVED_PLAN_NODES,
    RESUME_GRAPH_KEY,
)
from austere.app.runtime.state import RunSlot, RuntimeResources
from austere.app.runtime.steer import SteerInbox
from austere.core.context import (
    NoticeSource,
    PendingReminders,
    RuntimeReminder,
    RuntimeReminderProvider,
    ToolReminderProvider,
    collect_runtime_reminders,
    has_pending_wake,
    inject_user_message,
)
from austere.core.context.builders.adaptive import AdaptiveHistoryBuilder
from austere.core.context.builders.base import ContextBuilder
from austere.core.context.history_metadata import HistoryMetadata, HostContext
from austere.core.context.history_store import HistoryStore
from austere.core.instructions import (
    InstructionBundle,
    InstructionSource,
)
from austere.core.llm import ModelRouter
from austere.core.persistence import (
    GraphMetadata,
    PlanFileStore,
    RunCheckpointRecord,
    RunSnapshot,
    SavedRunRecord,
    SQLiteRunStore,
    SubagentOutputStore,
    ToolOutputStore,
    restore_run,
)
from austere.core.persistence.rollback_operation import RollbackPendingError, RollbackRecoveryInfo
from austere.core.persistence.web_pages import WebPageStore
from austere.core.prompts.model import PromptLayer
from austere.core.resources import AustereResourceResolver
from austere.core.runtime.compaction_state import clear_compact_completed, request_force_compact
from austere.core.runtime.event import Event
from austere.core.runtime.human import is_awaiting_human, is_waiting_for_human
from austere.core.runtime.interrupts import clear_user_stop, take_cancel_reason
from austere.core.runtime.plan import (
    activate_plan_mode,
    clear_plan_entry_used,
    deactivate_plan_mode,
    is_plan_active,
    normalize_plan_state,
)
from austere.core.runtime.rollback import RollbackPreview, RollbackResult, build_rollback_preview
from austere.core.runtime.run import Run
from austere.core.runtime.tool_recovery import clear_recovered_stop_after_batch
from austere.core.runtime.turn_state import drop_pending_tool_calls, reopen_for_input
from austere.core.skills import SkillRegistry, builtin_skills_root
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
from austere.core.tools.flow.safety_review import (
    CommandSafetyReviewer,
)
from austere.core.tools.implementations.reminder import ReminderRegistry
from austere.core.tools.implementations.reminder.registry import invalidate_reminders
from austere.core.tools.implementations.shell import execution_tool_name
from austere.core.tools.implementations.shell.bash_prefix_approval import (
    BashApprovalPrefixStore,
    derive_bash_approval_pattern,
)
from austere.core.tools.implementations.subagent import (
    SubagentTaskRegistry,
)
from austere.core.tools.providers import (
    MCPServerConfig,
)

_DEFAULT_CANCEL_REASON = "interrupted before execution"


def _option(name: str) -> property:
    """Read-only facade view of a construction option."""
    return property(lambda self: getattr(self.options, name), doc=f"Construction option `{name}`.")


def _resource(name: str) -> property:
    """Facade view of a shared store or registry held in RuntimeResources."""

    def get(self):
        return getattr(self.resources, name)

    def set_(self, value) -> None:
        setattr(self.resources, name, value)

    return property(get, set_, doc=f"Shared runtime resource `{name}`.")


class AgentRuntimeV2:
    tool_mode = _option("tool_mode")
    mcp_mode = _option("mcp_mode")
    mcp_workspace = _option("mcp_workspace")
    minimal_env = _option("minimal_env")
    env_allow = _option("env_allow")
    sandbox_writable = _option("sandbox_writable")
    mcp_server_configs = _option("mcp_server_configs")
    tool_selection = _option("tool_selection")
    plan_mode_tool = _option("plan_mode_tool")
    prompt_profile = _option("prompt_profile")
    instruction_cwd = _option("instruction_cwd")
    autosave = _option("autosave")
    run_store_path = _option("run_store_path")
    memory_enabled = _option("memory_enabled")
    memory_root = _option("memory_root")
    global_skill_roots = _option("global_skill_roots")
    skills_enabled = _option("skills_enabled")
    resume_command_base = _option("resume_command_base")
    safety_review_llm_config = _option("safety_review_llm_config")
    safety_review_timeout = _option("safety_review_timeout")
    web_fetch_llm_config = _option("web_fetch_llm_config")
    web_fetch_timeout = _option("web_fetch_timeout")
    subagent_executor = _option("subagent_executor")
    subagent_background = _option("subagent_background")
    reminder_tools = _option("reminder_tools")
    subagent_max_concurrent = _option("subagent_max_concurrent")
    git_confine_to_workspace = _option("git_confine_to_workspace")
    tool_vision = _option("tool_vision")
    policy = _option("policy")

    run_store = _resource("run_store")
    tool_journal = _resource("tool_journal")
    tool_output_store = _resource("tool_output_store")
    web_page_store = _resource("web_page_store")
    plan_file_store = _resource("plan_file_store")
    subagent_output_store = _resource("subagent_output_store")
    bash_approval_prefix_store = _resource("bash_approval_prefix_store")
    skill_registry = _resource("skill_registry")
    subagent_registry = _resource("subagent_registry")
    reminder_registry = _resource("reminder_registry")
    resource_resolver = _resource("resource_resolver")

    def __init__(self, *args, **kwargs) -> None:
        options = RuntimeOptions(*args, **kwargs)
        self.options = options
        self.notices = TurnNotices()
        self.slot = RunSlot(self._new_run())
        # Session-switchable model settings; initial values come from options.
        self.llm_config = options.llm_config
        self.model_provider_alias = options.model_provider_alias
        self.token_budget = options.token_budget
        self.compact_threshold = options.compact_threshold
        self.max_auto_steps = options.max_auto_steps
        self.retry_delays = options.retry_delays
        self.discard_unknown_reasoning = False
        self.force_compact = options.force_compact
        self.instructions = options.instructions
        self.model_router: ModelRouter | None = None
        self._llm: object = None
        self._retired_llms: list[object] = []
        self.provider: ToolProvider | None = None
        self.executor: ToolExecutor | None = None
        self.approval_callback: object = None
        self._safety_reviewer: CommandSafetyReviewer | None = None
        self._active_configs: list[MCPServerConfig] = []
        self.latest_run_used_workspace_fallback = False
        self._active_checkpoint_id = ""
        self._memory_initialization_error: str | None = None
        # True only when the runtime auto-resolved its own instruction bundle
        # (constructed with instructions=None). A caller-provided bundle is owned by
        # the caller and must not be overwritten by runtime re-resolution.
        self._runtime_owned_instructions = False
        self._workspace_roots: tuple[Path, ...] = ()
        self._current_project_memory_id = ""
        # notice_sources are the one-shot notifications every channel peeks and
        # marks after injecting; those with has_pending can open an idle wake.
        # runtime_reminder_providers are pure projections run at turn opening;
        # tool_reminder_providers run per tool observation after the batch lands
        # in history (wired into GraphEngine by the runners).
        self.notice_sources: list[NoticeSource] = []
        self.runtime_reminder_providers: list[RuntimeReminderProvider] = []
        self.tool_reminder_providers: list[ToolReminderProvider] = []
        # summary_reminder_providers regenerate no-carry state projections right
        # after every summary the engine writes (wired via GraphEngine's
        # summary_reminder_provider by the runners).
        self.summary_reminder_providers: list[RuntimeReminderProvider] = []
        # In-process /steer input for the running react turn; opened and drained
        # by AgentSession around each turn, never persisted.
        self.steer_inbox = SteerInbox()
        # Monotonic count of begin_turn user messages that entered history. Lives
        # on the runtime (not the run) so load/clear never move it backwards;
        # frontends compare it across a submit to decide whether bound attachments
        # were consumed. History length cannot answer that: opening a turn may
        # append canceled tool observations before the message's ingest fails.
        self.landed_user_inputs = 0
        self._rollback_reload_required = False
        self._assemble()

    @property
    def run(self) -> Run:
        return self.slot.run

    @run.setter
    def run(self, run: Run) -> None:
        self.slot.replace(run)

    @property
    def history(self) -> HistoryStore:
        return self.slot.history

    def _assemble(self) -> None:
        options = self.options
        self._instruction_cwd_path = (
            (Path(options.instruction_cwd) if options.instruction_cwd is not None else Path.cwd())
            .expanduser()
            .resolve(strict=False)
        )
        self._workspace_roots = instructions_mod.resolve_instruction_workspaces(self, self._instruction_cwd_path)
        self._current_project_memory_id = instructions_mod.derive_project_memory_id(self._workspace_roots[0])
        bash_approval_prefix_store = BashApprovalPrefixStore(self._instruction_cwd_path)
        bash_approval_prefix_store.install_into_policy(self.policy)
        if options.memory_enabled:
            instructions_mod.bootstrap_memory_store(self)
        run_store = options.run_store if options.run_store is not None else SQLiteRunStore(options.run_store_path)
        # Plan drafts, web pages and subagent answers live beside the run's
        # persisted data when the store has a disk root; a memory run store gets
        # a lazily created temp root instead. Subagent answers are stored even
        # without a subagent executor: resuming a run that spawned subagents must
        # be able to read the answers back regardless of this session's tooling.
        disk_root = run_store.runs_root if isinstance(run_store, SQLiteRunStore) else None
        self.resources = RuntimeResources(
            run_store=run_store,
            tool_journal=options.tool_journal,
            tool_output_store=ToolOutputStore(disk_root) if disk_root is not None else None,
            web_page_store=WebPageStore(disk_root),
            plan_file_store=PlanFileStore(disk_root),
            subagent_output_store=SubagentOutputStore(disk_root),
            bash_approval_prefix_store=bash_approval_prefix_store,
            skill_registry=SkillRegistry(
                builtin_root=builtin_skills_root(),
                global_roots=self._skills_root_paths(),
                project_roots=[path / ".austere" / "skills" for path in self._workspace_roots],
            ),
        )
        if self.instructions is None:
            self.instructions = self._resolve_runtime_instructions()
            self._runtime_owned_instructions = True
        if options.subagent_executor is not None and options.subagent_background:
            self.resources.subagent_registry = SubagentTaskRegistry(
                executor=options.subagent_executor,
                output_store=self.subagent_output_store,
                max_concurrent=options.subagent_max_concurrent,
            )
        if self.resources.tool_journal is None:
            self.resources.tool_journal = build_tool_journal(self)
        if options.reminder_tools:
            self.resources.reminder_registry = ReminderRegistry(lambda: self.run.state.data)
        self.resources.resource_resolver = AustereResourceResolver.for_runtime(
            tool_output_store=self.tool_output_store,
            web_page_store=self.web_page_store,
            current_run_id=lambda: self.run.id,
            memory_root=instructions_mod.memory_root_path(self) if options.memory_enabled else None,
            current_workspace_id=self._current_workspace_id if options.memory_enabled else None,
            plan_file_store=self.plan_file_store,
            subagent_output_store=self.subagent_output_store,
            skill_registry=self.skill_registry if options.skills_enabled else None,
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
        self.notices.reset()

    def clear_history(self) -> None:
        self._rollback_reload_required = False
        if self.reminder_registry is not None:
            self.reminder_registry.reset()
        self.slot.replace(self._new_run())
        if self.subagent_registry is not None:
            # Run switch: tasks owned by the old run can never deliver to the
            # fresh one — cancel the running, shed the undrained. (Same
            # settlement as the in-process load_run path.)
            self.subagent_registry.reconcile_for_run(self.run.id)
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
        context: Sequence[HostContext] = (),
    ) -> Run:
        self.require_recovery_resolved()
        # Plan mode is persistent: ordinary user input does NOT cancel it, so
        # a clarification exchange during planning stays in plan mode. Exit is
        # an approved exit_plan_mode call or an explicit user command.

        def inject() -> None:
            user_message = ingest_user_attachments(user_input, attachments, self.run.artifacts, context=context)
            inject_user_message(self.history, user_message, run_id=self.run.id, host_context=context)
            self.landed_user_inputs += 1
            inject_turn_reminders(self, on_event=on_event)

        self._open_turn(checkpoint_summary=persistence_mod.input_checkpoint_summary(user_input), inject=inject)
        if self.force_compact:
            request_force_compact(self.run.state)
            self.force_compact = False
        return self.run

    def begin_wake_turn(self, *, on_event: Callable[[Event], None] | None = None) -> Run | None:
        """Start a turn with no user message, opened by pending notices.

        The wake mechanism only creates an injection opportunity: it asks the
        notice-source registry whether any wake-capable source has something
        pending, then runs the same turn-opening pass as begin_turn. Returns
        None — leaving run state untouched — when nothing is pending (already
        delivered elsewhere), so a stale doorbell never produces an empty turn
        whose history would end without a user-role message. For the same
        reason a wake-capable source whose peek fails raises out of here
        instead of being skipped: the turn would otherwise run the model on
        no new message, and the still-pending notice would re-wake into
        another empty turn.

        Peek → checkpoint → append → mark: the checkpoint write can fail (real
        store I/O, no internal catch) before anything is injected, and marks
        run only once the notice is in history, so a failure keeps every
        notification deliverable by a later channel. The whole sequence is
        synchronous (no await), and nothing else injects while no turn is
        active, so peek/mark cannot race.
        """
        self.require_recovery_resolved()
        if not self.has_pending_wake():
            return None
        self._open_turn(
            checkpoint_summary="[background completion wake]",
            inject=lambda: inject_turn_reminders(self, on_event=on_event, wake=True),
        )
        return self.run

    def has_pending_wake(self) -> bool:
        """True when a wake-capable notice source has something pending."""
        return has_pending_wake(self.notice_sources)

    def _open_turn(self, *, checkpoint_summary: str, inject: Callable[[], None]) -> None:
        """Turn-opening steps shared by begin_turn and begin_wake_turn.

        Close the previous turn's open tool batch, checkpoint, then inject.
        The checkpoint precedes every injection so its failure consumes no
        notification.
        """
        self._cancel_pending_tool_calls_before_new_input()
        # The gate's no-progress flag is scoped to one uninterrupted pass:
        # new input adds fresh compactable material, so "the last
        # compaction could not shrink the context" no longer follows.
        clear_compact_completed(self.run.state)
        awaiting_human = is_awaiting_human(self.run.state)
        self.clear_resume_graph()
        self.create_run_checkpoint(kind="turn_start", summary=checkpoint_summary)
        inject()
        reopen_for_input(self.run.state, awaiting_human=awaiting_human)

    def register_notice_source(self, source: NoticeSource) -> None:
        self.notice_sources.append(source)

    def register_runtime_reminder_provider(self, provider: RuntimeReminderProvider) -> None:
        self.runtime_reminder_providers.append(provider)

    def register_tool_reminder_provider(self, provider: ToolReminderProvider) -> None:
        self.tool_reminder_providers.append(provider)

    def register_summary_reminder_provider(self, provider: RuntimeReminderProvider) -> None:
        self.summary_reminder_providers.append(provider)

    def collect_tool_reminders(self, observations: Sequence[ToolObservation]) -> PendingReminders:
        """Fail-safe batch collector the runners wire into GraphEngine.

        Peeks only; GraphEngine injects the result and the marks run after
        the append.
        """
        # GraphEngine calls this only after all observations of a closed
        # batch landed, before updating pending_tool_calls. This boundary
        # also exists when autosave (and the checkpoint callback) is off.
        rollback_recovery_mod.flush_abandon_notices(self.run, tool_batch_complete=True)
        return collect_tool_batch_reminders(self, observations)

    def collect_summary_reminders(self) -> tuple[RuntimeReminder, ...]:
        """Fail-safe collector the runners wire into GraphEngine."""
        return collect_runtime_reminders(self.summary_reminder_providers)

    # --- 手动压缩（实现在 compaction.py） ---

    def begin_manual_compact(self) -> Run:
        self.require_recovery_resolved()
        return compaction_mod.begin_manual_compact(self)

    def _manual_compact_input_boundary(self) -> None:
        compaction_mod.manual_compact_input_boundary(self)

    def begin_plan_turn(
        self,
        user_input: str,
        *,
        attachments: Sequence[AttachmentInput] | None = None,
        on_event: Callable[[Event], None] | None = None,
        context: Sequence[HostContext] = (),
    ) -> Run:
        """User-initiated plan-mode entry: flip the flag, then an ordinary turn.

        The user message is plain history; the normal begin-turn reminder
        projects the plan state without replacing the resident prompt.
        """
        if self.prompt_profile == "explorer":
            raise ValueError("explorer runtimes cannot enter plan mode")
        activate_plan_mode(self.run.state, user_input, entered_by="user")
        return self.begin_turn(user_input, attachments=attachments, on_event=on_event, context=context)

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
        clear_user_stop(self.run.state)
        # New user input resets the per-turn agent plan-entry limit.
        clear_plan_entry_used(self.run.state)
        reason = take_cancel_reason(self.run.state)
        if reason or pending:
            # Consumed by reminders.interrupt_reminders at the next begin_turn. A
            # recorded reason without pending calls is a stop mid-text; it
            # still deserves the explanation.
            self.notices.stash_interrupt(reason or default_reason, len(pending))
        if pending:
            self._record_canceled_tool_calls(pending, reason or default_reason, self._pending_tool_node_id())
            drop_pending_tool_calls(self.run.state)
            clear_recovered_stop_after_batch(self.run.state)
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
        try:
            self.require_recovery_resolved()
        except RollbackPendingError:
            return False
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
        self.require_recovery_resolved()
        rollback_recovery_mod.flush_abandon_notices(self.run)
        return persistence_mod.save_run(self, graph_name=graph_name, graph_version=graph_version)

    def checkpoint_run(
        self,
        _run: Run | None = None,
        *,
        graph_name: str = "plannable_react",
        graph_version: int = 1,
    ) -> None:
        self.require_recovery_resolved()
        rollback_recovery_mod.flush_abandon_notices(_run or self.run)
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
        self.require_recovery_resolved()
        if snapshot is None:
            rollback_recovery_mod.flush_abandon_notices(self.run)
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
        rollback_recovery_mod._supported_store(self)
        checkpoint = self.run_store.load_run_checkpoint(self.run.id, checkpoint_id)
        mutations = self.run_store.list_workspace_mutations(
            self.run.id, after_sequence=checkpoint.sequence, strict=True
        )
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
        return rollback_recovery_mod.start(
            self,
            checkpoint_id,
            restore_workspace=restore_workspace,
            force=force,
        )

    def rollback_recovery(self) -> RollbackRecoveryInfo | None:
        operation = rollback_recovery_mod.operation(self)
        return operation.info() if operation is not None else None

    def require_recovery_resolved(self) -> None:
        rollback_recovery_mod.require_resolved(self)

    def retry_rollback(self, *, force: bool = False) -> RollbackResult:
        return rollback_recovery_mod.retry(self, force=force)

    def abandon_rollback(self) -> RollbackRecoveryInfo:
        return rollback_recovery_mod.abandon(self)

    def load_run(self, run_id: str) -> RunSnapshot:
        snapshot = self.run_store.load(run_id)
        checkpoints = self.run_store.list_run_checkpoints(snapshot.run_id)
        recovery = self.run_store.rollback_operation(run_id) if hasattr(self.run_store, "rollback_operation") else None
        if recovery is None or not recovery.pending:
            snapshot = persistence_mod.sync_loaded_snapshot_to_latest_rollback(self, snapshot, checkpoints)
        # Resume re-resolves instructions for the current host instead of
        # restoring the snapshot's frozen bundle: the effective tool mode (and
        # thus the sandbox/host guidance) comes from this process, and a frozen
        # prompt could misdescribe the actual execution environment (e.g. a
        # sandbox-mode run resumed on a backend-less host that degraded to
        # host mode). The persisted bundle stays in the snapshot for audit.
        self.refresh_runtime_instructions()
        self.slot.replace(restore_run(snapshot))
        if self.reminder_registry is not None:
            self.reminder_registry.reset()
        invalidate_reminders(self.run.state.data, reason="restart")
        self._reset_turn_notices()
        # Legacy snapshots may carry an active plan-review-loop state the
        # collapsed runtime cannot resume; clear it instead of trusting it.
        normalize_plan_state(self.run.state)
        self.force_compact = False
        self.latest_run_used_workspace_fallback = False
        self._active_checkpoint_id = checkpoints[-1].checkpoint_id if checkpoints else ""
        self._rollback_reload_required = bool(recovery is not None and recovery.phase == "abandoned")
        if recovery is None or not recovery.pending:
            reconcile_tool_journal_after_load(self)
            rollback_recovery_mod.flush_abandon_notices(self.run)
            self._rollback_reload_required = False
            if recovery is not None:
                rollback_recovery_mod.cleanup(self, recovery)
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

    def _skills_root_paths(self) -> tuple[Path, ...]:
        return instructions_mod.skills_root_paths(self)

    def _current_workspace_id(self) -> str:
        return instructions_mod.current_workspace_id(self)

    def _filesystem_readonly_roots(self) -> list[str]:
        return instructions_mod.filesystem_readonly_roots(self)

    def _subagent_instruction_sources(self) -> tuple[InstructionSource, ...]:
        return instructions_mod.subagent_instruction_sources(self)

    def _snapshot_metadata(self) -> GraphMetadata:
        return instructions_mod.snapshot_metadata(self)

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
