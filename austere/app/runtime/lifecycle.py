"""Run replacement: clearing the conversation, loading a saved run, installing a
rollback result.

Each entry point is an ordered sequence across several services; the order is
load-bearing (see the comments in :meth:`RunLifecycle.load`). Every path that
replaces the run drops the one-shot turn notices, since they describe the
run they were stashed for.
"""

from __future__ import annotations

import uuid

from austere.app.runtime.notices import TurnNotices
from austere.app.runtime.persistence import PersistenceService
from austere.app.runtime.recovery import JournalRecovery
from austere.app.runtime.reminders import ReminderService, history_spawned_subagent_ids
from austere.app.runtime.rollback import RollbackService
from austere.app.runtime.run_keys import flush_abandon_notices
from austere.app.runtime.state import RunSlot, RuntimeResources
from austere.app.runtime.turns import TurnService
from austere.app.runtime.workspace import WorkspaceService
from austere.core.context.history_store import HistoryStore
from austere.core.persistence import RunSnapshot, restore_run
from austere.core.runtime.plan import normalize_plan_state
from austere.core.runtime.run import Run
from austere.core.tools.implementations.reminder.registry import invalidate_reminders


def new_run() -> Run:
    return Run(id=str(uuid.uuid4()), history=HistoryStore())


class RunLifecycle:
    def __init__(
        self,
        slot: RunSlot,
        resources: RuntimeResources,
        workspace: WorkspaceService,
        notices: TurnNotices,
        persistence: PersistenceService,
        recovery: JournalRecovery,
        rollbacks: RollbackService,
        reminders: ReminderService,
        turns: TurnService,
    ) -> None:
        self._slot = slot
        self._resources = resources
        self._workspace = workspace
        self._notices = notices
        self._persistence = persistence
        self._recovery = recovery
        self._rollbacks = rollbacks
        self._reminders = reminders
        self._turns = turns

    def clear(self) -> None:
        resources = self._resources
        self._rollbacks.reload_required = False
        if resources.reminder_registry is not None:
            resources.reminder_registry.reset()
        self._slot.replace(new_run())
        if resources.subagent_registry is not None:
            # Run switch: tasks owned by the old run can never deliver to the
            # fresh one — cancel the running, shed the undrained. (Same
            # settlement as the in-process load path.)
            resources.subagent_registry.reconcile_for_run(self._slot.run.id)
        self._notices.reset()
        self._turns.force_compact = False
        self._persistence.active_checkpoint_id = ""
        self._workspace.refresh()

    def load(self, run_id: str) -> RunSnapshot:
        resources = self._resources
        store = resources.run_store
        snapshot = store.load(run_id)
        checkpoints = store.list_run_checkpoints(snapshot.run_id)
        recovery = store.rollback_operation(run_id) if hasattr(store, "rollback_operation") else None
        if recovery is None or not recovery.pending:
            snapshot = self._persistence.sync_loaded_snapshot_to_latest_rollback(snapshot, checkpoints)
        # Resume re-resolves instructions for the current host instead of
        # restoring the snapshot's frozen bundle: the effective tool mode (and
        # thus the sandbox/host guidance) comes from this process, and a frozen
        # prompt could misdescribe the actual execution environment (e.g. a
        # sandbox-mode run resumed on a backend-less host that degraded to
        # host mode). The persisted bundle stays in the snapshot for audit.
        self._workspace.refresh()
        self._slot.replace(restore_run(snapshot))
        run = self._slot.run
        if resources.reminder_registry is not None:
            resources.reminder_registry.reset()
        invalidate_reminders(run.state.data, reason="restart")
        self._notices.reset()
        # Legacy snapshots may carry an active plan-review-loop state the
        # collapsed runtime cannot resume; clear it instead of trusting it.
        normalize_plan_state(run.state)
        self._turns.force_compact = False
        self._persistence.latest_run_used_workspace_fallback = False
        self._persistence.active_checkpoint_id = checkpoints[-1].checkpoint_id if checkpoints else ""
        self._rollbacks.reload_required = bool(recovery is not None and recovery.phase == "abandoned")
        if recovery is None or not recovery.pending:
            self._recovery.reconcile_after_load()
            flush_abandon_notices(run)
            self._rollbacks.reload_required = False
            if recovery is not None:
                self._rollbacks.cleanup(recovery)
        if resources.subagent_registry is not None:
            # In-process load: tasks owned by another run can never deliver
            # here — cancel the running, shed the undrained. Tasks owned by
            # the loaded run itself stay alive (their notifications still
            # arrive), and the lost scan below must not declare them lost.
            resources.subagent_registry.reconcile_for_run(run.id)
        self._reminders.stash_lost_subagent_notice()
        return snapshot

    def adopt_snapshot(self, snapshot: RunSnapshot) -> None:
        """Make a committed rollback/abandon snapshot the live run."""
        self._slot.replace(restore_run(snapshot))
        self._workspace.adopt_snapshot_instructions(snapshot.runtime_instructions)

    def after_rollback(self, result_checkpoint_id: str) -> None:
        resources = self._resources
        run = self._slot.run
        if resources.reminder_registry is not None:
            resources.reminder_registry.reset()
        self._notices.reset()
        if resources.subagent_registry is not None:
            resources.subagent_registry.settle_tasks_not_in(run.id, history_spawned_subagent_ids(run.history))
        self._reminders.stash_lost_subagent_notice(cause="rollback")
        self._turns.force_compact = False
        self._persistence.active_checkpoint_id = result_checkpoint_id
