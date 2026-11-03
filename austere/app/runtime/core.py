"""AgentRuntimeV2：运行时门面，只负责组合服务与委托。

状态全部归各服务独占（同包）：
- options（构造参数）、state（RunSlot 当前 run、RuntimeResources 共享存储与注册表）
- notices（一次性回合通知）、models（模型客户端与可切换设置）
- workspace（工作区身份、记忆与技能根、指令包）、tooling（start/close 第二段装配）
- persistence（快照/检查点/存档）、recovery（journal 崩溃恢复）
- rollback（回滚与恢复）、reminders（提醒与通知来源）、task_control（用户 kill）
- turns（开回合、计划模式、手动压缩）、lifecycle（清空/加载/回滚安装的有序编排）

服务之间按构造顺序显式传递依赖；存在互相调用的两处（persistence 的回滚守卫与
加载回调、rollback 的运行替换）在构造后经回调绑定。服务不持有门面。
门面保留原有公共方法与只读属性，供 session、runners、views、SDK 与 CLI 使用。
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Sequence

from austere.app.attachments import AttachmentInput
from austere.app.runtime.lifecycle import RunLifecycle, new_run
from austere.app.runtime.models import ModelService
from austere.app.runtime.notices import TurnNotices
from austere.app.runtime.options import RuntimeOptions
from austere.app.runtime.persistence import PersistenceService
from austere.app.runtime.recovery import JournalRecovery, build_tool_journal
from austere.app.runtime.reminders import ReminderService
from austere.app.runtime.rollback import RollbackService
from austere.app.runtime.state import RunSlot, RuntimeResources
from austere.app.runtime.task_control import BackgroundTasks, UserKillCommandOutcome
from austere.app.runtime.tooling import ToolingService
from austere.app.runtime.turns import TurnService
from austere.app.runtime.workspace import WorkspaceService
from austere.core.context import (
    NoticeSource,
    PendingReminders,
    RuntimeReminder,
    RuntimeReminderProvider,
    ToolReminderProvider,
)
from austere.core.context.builders.adaptive import AdaptiveHistoryBuilder
from austere.core.context.builders.base import ContextBuilder
from austere.core.context.history_metadata import HostContext
from austere.core.persistence import (
    PlanFileStore,
    RunCheckpointRecord,
    RunSnapshot,
    SavedRunRecord,
    SQLiteRunStore,
    SubagentOutputStore,
    ToolOutputStore,
)
from austere.core.persistence.rollback_operation import RollbackRecoveryInfo
from austere.core.persistence.web_pages import WebPageStore
from austere.core.resources import AustereResourceResolver
from austere.core.runtime.event import Event
from austere.core.runtime.rollback import RollbackPreview, RollbackResult
from austere.core.runtime.run import Run
from austere.core.skills import SkillRegistry, builtin_skills_root
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.implementations.reminder import ReminderRegistry
from austere.core.tools.implementations.shell.bash_prefix_approval import BashApprovalPrefixStore
from austere.core.tools.implementations.subagent import SubagentTaskRegistry


def _option(name: str) -> property:
    """Read-only facade view of a construction option."""
    return property(lambda self: getattr(self.options, name), doc=f"Construction option `{name}`.")


def _delegate(owner: str, name: str) -> property:
    """Read-only facade view of state owned by one runtime service or holder."""
    return property(lambda self: getattr(getattr(self, owner), name), doc=f"`{owner}.{name}` (owned by that service).")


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
    web_search_config = _option("web_search_config")
    subagent_executor = _option("subagent_executor")
    subagent_background = _option("subagent_background")
    reminder_tools = _option("reminder_tools")
    time_reminder = _option("time_reminder")
    subagent_max_concurrent = _option("subagent_max_concurrent")
    git_confine_to_workspace = _option("git_confine_to_workspace")
    tool_vision = _option("tool_vision")
    policy = _option("policy")

    run = _delegate("slot", "run")
    history = _delegate("slot", "history")

    run_store = _delegate("resources", "run_store")
    tool_journal = _delegate("resources", "tool_journal")
    tool_output_store = _delegate("resources", "tool_output_store")
    web_page_store = _delegate("resources", "web_page_store")
    plan_file_store = _delegate("resources", "plan_file_store")
    subagent_output_store = _delegate("resources", "subagent_output_store")
    bash_approval_prefix_store = _delegate("resources", "bash_approval_prefix_store")
    skill_registry = _delegate("resources", "skill_registry")
    subagent_registry = _delegate("resources", "subagent_registry")
    reminder_registry = _delegate("resources", "reminder_registry")
    resource_resolver = _delegate("resources", "resource_resolver")

    llm_config = _delegate("models", "llm_config")
    model_provider_alias = _delegate("models", "model_provider_alias")
    token_budget = _delegate("models", "token_budget")
    compact_threshold = _delegate("models", "compact_threshold")
    max_auto_steps = _delegate("models", "max_auto_steps")
    retry_delays = _delegate("models", "retry_delays")
    discard_unknown_reasoning = _delegate("models", "discard_unknown_reasoning")
    model_router = _delegate("models", "router")

    provider = _delegate("tooling", "provider")
    executor = _delegate("tooling", "executor")
    approval_callback = _delegate("tooling", "approval_callback")

    instructions = _delegate("workspace", "instructions")
    instruction_layers = _delegate("workspace", "instruction_layers")

    notice_sources = _delegate("reminders", "notice_sources")
    runtime_reminder_providers = _delegate("reminders", "runtime_reminder_providers")
    tool_reminder_providers = _delegate("reminders", "tool_reminder_providers")
    summary_reminder_providers = _delegate("reminders", "summary_reminder_providers")

    force_compact = _delegate("turns", "force_compact")
    landed_user_inputs = _delegate("turns", "landed_user_inputs")
    steer_inbox = _delegate("turns", "steer_inbox")

    latest_run_used_workspace_fallback = _delegate("persistence", "latest_run_used_workspace_fallback")

    # __init__ forwards to RuntimeOptions; expose its parameters to help()/IDEs.
    __signature__ = inspect.signature(RuntimeOptions)

    def __init__(self, *args, **kwargs) -> None:
        """参数即 `RuntimeOptions` 的字段，构造时校验。"""
        options = RuntimeOptions(*args, **kwargs)
        self.options = options
        self.slot = slot = RunSlot(new_run())
        self.notices = notices = TurnNotices()
        self.models = models = ModelService(options, slot)
        self.workspace = workspace = WorkspaceService(options, slot, models)
        self.resources = resources = self._build_resources(options, slot, workspace)
        workspace.attach(resources)
        self.reminders = reminders = ReminderService(options, slot, resources, notices)
        self.recovery = recovery = JournalRecovery(slot, resources, notices, reminders)
        # persistence <-> rollback and rollback <-> lifecycle call each other;
        # the closures below resolve the later-built service at call time.
        self.persistence = persistence = PersistenceService(
            options,
            slot,
            resources,
            workspace,
            require_resolved=lambda: rollbacks.require_resolved(),
            load_run=lambda run_id: lifecycle.load(run_id),
        )
        self.rollbacks = rollbacks = RollbackService(slot, resources, workspace, persistence, recovery)
        self.background = BackgroundTasks(slot, resources, notices)
        self.turns = turns = TurnService(options, slot, notices, persistence, reminders, rollbacks)
        self.lifecycle = lifecycle = RunLifecycle(
            slot, resources, workspace, notices, persistence, recovery, rollbacks, reminders, turns
        )
        rollbacks.attach_lifecycle(lifecycle)
        self.tooling = ToolingService(
            options,
            slot,
            resources,
            models,
            workspace_dirs=workspace.workspace_dirs,
            workspace_roots=lambda: workspace.roots,
            readonly_roots=workspace.readonly_roots,
            active_checkpoint_id=lambda: persistence.active_checkpoint_id,
        )
        reminders.register_builtin_providers()

    @staticmethod
    def _build_resources(options: RuntimeOptions, slot: RunSlot, workspace: WorkspaceService) -> RuntimeResources:
        bash_approval_prefix_store = BashApprovalPrefixStore(workspace.cwd)
        bash_approval_prefix_store.install_into_policy(options.policy)
        run_store = options.run_store if options.run_store is not None else SQLiteRunStore(options.run_store_path)
        # Plan drafts, web pages and subagent answers live beside the run's
        # persisted data when the store has a disk root; a memory run store gets
        # a lazily created temp root instead. Subagent answers are stored even
        # without a subagent executor: resuming a run that spawned subagents must
        # be able to read the answers back regardless of this session's tooling.
        disk_root = run_store.runs_root if isinstance(run_store, SQLiteRunStore) else None
        tool_output_store = ToolOutputStore(disk_root) if disk_root is not None else None
        web_page_store = WebPageStore(disk_root)
        plan_file_store = PlanFileStore(disk_root)
        subagent_output_store = SubagentOutputStore(disk_root)
        skill_registry = SkillRegistry(
            builtin_root=builtin_skills_root(),
            global_roots=workspace.skills_root_paths(),
            project_roots=[path / ".austere" / "skills" for path in workspace.roots],
        )
        subagent_registry = None
        if options.subagent_executor is not None and options.subagent_background:
            subagent_registry = SubagentTaskRegistry(
                executor=options.subagent_executor,
                output_store=subagent_output_store,
                max_concurrent=options.subagent_max_concurrent,
            )
        reminder_registry = ReminderRegistry(lambda: slot.run.state.data) if options.reminder_tools else None
        return RuntimeResources(
            run_store=run_store,
            tool_journal=options.tool_journal if options.tool_journal is not None else build_tool_journal(run_store),
            tool_output_store=tool_output_store,
            web_page_store=web_page_store,
            plan_file_store=plan_file_store,
            subagent_output_store=subagent_output_store,
            bash_approval_prefix_store=bash_approval_prefix_store,
            skill_registry=skill_registry,
            subagent_registry=subagent_registry,
            reminder_registry=reminder_registry,
            resource_resolver=AustereResourceResolver.for_runtime(
                tool_output_store=tool_output_store,
                web_page_store=web_page_store,
                current_run_id=lambda: slot.run.id,
                memory_root=workspace.memory_root() if options.memory_enabled else None,
                current_workspace_id=workspace.current_workspace_id if options.memory_enabled else None,
                plan_file_store=plan_file_store,
                subagent_output_store=subagent_output_store,
                skill_registry=skill_registry if options.skills_enabled else None,
            ),
        )

    # --- assembly and shutdown (tooling) ---

    async def start(self, approval_callback, user_question_callback=None) -> None:
        await self.tooling.start(approval_callback, user_question_callback)

    async def close(self) -> None:
        await self.tooling.close()

    def remember_bash_approval_prefix(self, invocation: ToolInvocation) -> str:
        return self.tooling.remember_bash_approval_prefix(invocation)

    def model_source(self) -> str:
        return self.models.model_source()

    async def kill_background_task(self, kind: str, task_id: str) -> UserKillCommandOutcome:
        """User-initiated kill: terminate + stash the notice in one call."""
        return await self.background.kill_background_task(kind, task_id)

    # --- turns ---

    def begin_turn(
        self,
        user_input: str,
        *,
        attachments: Sequence[AttachmentInput] | None = None,
        on_event: Callable[[Event], None] | None = None,
        context: Sequence[HostContext] = (),
    ) -> Run:
        return self.turns.begin(user_input, attachments=attachments, on_event=on_event, context=context)

    def begin_wake_turn(self, *, on_event: Callable[[Event], None] | None = None) -> Run | None:
        return self.turns.begin_wake(on_event=on_event)

    def begin_plan_turn(
        self,
        user_input: str,
        *,
        attachments: Sequence[AttachmentInput] | None = None,
        on_event: Callable[[Event], None] | None = None,
        context: Sequence[HostContext] = (),
    ) -> Run:
        return self.turns.begin_plan(user_input, attachments=attachments, on_event=on_event, context=context)

    def exit_plan_mode(self) -> bool:
        return self.turns.exit_plan()

    def begin_manual_compact(self) -> Run:
        return self.turns.begin_manual_compact()

    def can_resume(self) -> bool:
        return self.turns.can_resume()

    def is_resume_graph(self, graph_name: str) -> bool:
        return self.turns.is_resume_graph(graph_name)

    def clear_resume_graph(self, graph_name: str | None = None) -> None:
        self.turns.clear_resume_graph(graph_name)

    # --- reminders ---

    def has_pending_wake(self) -> bool:
        return self.reminders.has_pending_wake()

    def register_notice_source(self, source: NoticeSource) -> None:
        self.reminders.register_notice_source(source)

    def register_runtime_reminder_provider(self, provider: RuntimeReminderProvider) -> None:
        self.reminders.register_runtime_reminder_provider(provider)

    def register_tool_reminder_provider(self, provider: ToolReminderProvider) -> None:
        self.reminders.register_tool_reminder_provider(provider)

    def register_summary_reminder_provider(self, provider: RuntimeReminderProvider) -> None:
        self.reminders.register_summary_reminder_provider(provider)

    def collect_tool_reminders(self, observations: Sequence[ToolObservation]) -> PendingReminders:
        return self.reminders.collect_closed_batch(observations)

    def collect_summary_reminders(self) -> tuple[RuntimeReminder, ...]:
        return self.reminders.collect_summary_reminders()

    # --- run replacement ---

    def clear_history(self) -> None:
        self.lifecycle.clear()

    def load_run(self, run_id: str) -> RunSnapshot:
        return self.lifecycle.load(run_id)

    # --- persistence ---

    def snapshot(self, *, graph_name: str = "plannable_react", graph_version: int = 1) -> RunSnapshot:
        return self.persistence.snapshot(graph_name=graph_name, graph_version=graph_version)

    def save_run(self, *, graph_name: str = "plannable_react", graph_version: int = 1) -> RunSnapshot:
        return self.persistence.save_run(graph_name=graph_name, graph_version=graph_version)

    def checkpoint_run(
        self,
        _run: Run | None = None,
        *,
        graph_name: str = "plannable_react",
        graph_version: int = 1,
    ) -> None:
        self.persistence.checkpoint_run(_run, graph_name=graph_name, graph_version=graph_version)

    def active_checkpoint_id(self) -> str:
        return self.persistence.active_checkpoint_id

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
        return self.persistence.create_run_checkpoint(
            kind=kind,
            graph_name=graph_name,
            graph_version=graph_version,
            snapshot=snapshot,
            projection_saved=projection_saved,
            summary=summary,
        )

    def list_checkpoints(self, run_id: str | None = None) -> list[RunCheckpointRecord]:
        return self.persistence.list_checkpoints(run_id)

    def latest_turn_checkpoint(self) -> RunCheckpointRecord | None:
        return self.persistence.latest_turn_checkpoint()

    def list_saved_runs(self) -> list[RunSnapshot]:
        return self.persistence.list_saved_runs()

    def list_saved_run_records(self) -> list[SavedRunRecord]:
        return self.persistence.list_saved_run_records()

    def list_resumable_run_records(self, *, limit: int) -> list[SavedRunRecord]:
        return self.persistence.list_resumable_run_records(limit=limit)

    def list_loadable_run_records(self) -> list[SavedRunRecord]:
        return self.persistence.list_loadable_run_records()

    def delete_saved_run(self, run_id: str) -> None:
        self.persistence.delete_saved_run(run_id)

    def prune_done_runs(self) -> int:
        return self.persistence.prune_done_runs()

    def load_latest_run(self) -> RunSnapshot:
        return self.persistence.load_latest_run()

    # --- rollback ---

    def preview_rollback(self, checkpoint_id: str) -> RollbackPreview:
        return self.rollbacks.preview(checkpoint_id)

    def rollback(
        self,
        checkpoint_id: str,
        *,
        restore_workspace: bool = True,
        force: bool = False,
    ) -> RollbackResult:
        return self.rollbacks.start(checkpoint_id, restore_workspace=restore_workspace, force=force)

    def rollback_recovery(self) -> RollbackRecoveryInfo | None:
        return self.rollbacks.recovery_info()

    def require_recovery_resolved(self) -> None:
        self.rollbacks.require_resolved()

    def retry_rollback(self, *, force: bool = False) -> RollbackResult:
        return self.rollbacks.retry(force=force)

    def abandon_rollback(self) -> RollbackRecoveryInfo:
        return self.rollbacks.abandon()

    # --- instructions, skills and context ---

    def refresh_runtime_instructions(self) -> None:
        self.workspace.refresh()

    def reload_skills(self) -> None:
        self.workspace.reload_skills()

    def build_context_builders(self) -> tuple[ContextBuilder, AdaptiveHistoryBuilder]:
        return self.workspace.build_context_builders(self.tooling.executor.llm_tools())
