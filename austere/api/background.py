"""SDK view of background tasks: listing, kill mapping and stream projection.

Everything here reads the existing registries and notification events; there
is no parallel task tracking. Public kinds are ``shell`` / ``explore``; the
session layer calls them ``shell`` / ``subagent``.
"""

from __future__ import annotations

from typing import Any

from austere.api.types import BackgroundTask, BackgroundTaskKind
from austere.app.runtime import AgentRuntimeV2
from austere.app.views import build_shell_task_rows
from austere.core.runtime.event import Event, EventKind
from austere.core.tools.implementations.shell import background as shell_background
from austere.core.tools.implementations.shell.provider import execution_tool_name
from austere.core.tools.implementations.subagent import SUBAGENT_KILL_TOOL_NAME
from austere.core.tools.implementations.subagent.contracts import SUBAGENT_TOOL_NAME

SESSION_KINDS: dict[str, str] = {"shell": "shell", "explore": "subagent"}
_PUBLIC_KINDS: dict[str, BackgroundTaskKind] = {"shell": "shell", "subagent": "explore"}


def list_background_tasks(runtime: AgentRuntimeV2) -> tuple[BackgroundTask, ...]:
    shell = tuple(
        BackgroundTask("shell", row.task_id, row.command, row.elapsed_seconds, row.explanation)
        for row in build_shell_task_rows(runtime)
    )
    # Registry rows keep finished records too; the list is running-only and,
    # like the shell rows, scoped to what the current run owns.
    registry = runtime.subagent_registry
    explore = tuple(
        BackgroundTask("explore", row.task_id, row.task_brief, row.elapsed_seconds, row.latest_action)
        for row in (registry.rows_for_display(run_id=runtime.run.id) if registry is not None else ())
        if row.status == "running"
    )
    return shell + explore


def _int_or_none(value: Any) -> int | None:
    return value if type(value) is int else None


class BackgroundEventProjector:
    """Derive background-task stream events from one turn's runtime events.

    Started: the spawning tool call completed (explore result metadata, or the
    shell task registered under the call's invocation id). Finished: a
    completion / host-kill notification reached the agent (except a host kill
    still settling), or one of the
    agent's own calls reported structurally that it ended the task (kill) or
    first showed the agent its exit (output read, or a kill of a task that had
    already exited). Tools mark only that first observation, so each end is
    reported once. Nothing is inferred from text or from a task disappearing,
    which a concurrent host kill can also cause.
    """

    def __init__(self) -> None:
        shell = execution_tool_name()
        self._shell_spawn = shell
        self._kill_kinds: dict[str, BackgroundTaskKind] = {f"{shell}_kill": "shell", SUBAGENT_KILL_TOOL_NAME: "explore"}
        self._shell_exit_reporters = frozenset({f"{shell}_output", f"{shell}_kill"})

    def completed(self, payload: dict[str, Any], *, step_id: str) -> list[tuple[str, dict[str, Any]]]:
        """Return ``(event, fields)`` pairs; event is ``started`` or ``finished``."""
        name = payload.get("name")
        call_id = str(payload.get("tool_call_id", ""))
        if payload.get("status") != "ok":
            return []
        metadata = payload.get("display_metadata") or {}
        if name == SUBAGENT_TOOL_NAME:
            spawn = metadata.get("subagent_background")
            if isinstance(spawn, dict) and spawn.get("task_id"):
                return [
                    (
                        "started",
                        {
                            "kind": "explore",
                            "task_id": str(spawn["task_id"]),
                            "description": str(spawn.get("task", "")),
                            "tool_call_id": call_id,
                            "step_id": step_id,
                        },
                    )
                ]
            return []
        if name == self._shell_spawn:
            if (payload.get("arguments") or {}).get("run_in_background") is not True:
                return []
            state = shell_background.task_for_invocation(str(payload.get("invocation_id") or ""))
            if state is None:
                return []
            return [
                (
                    "started",
                    {
                        "kind": "shell",
                        "task_id": state.task_id,
                        "description": state.command,
                        "tool_call_id": call_id,
                        "step_id": step_id,
                    },
                )
            ]
        killed = metadata.get("background_kill")
        if name in self._kill_kinds and isinstance(killed, dict) and killed.get("task_id"):
            fields = {"kind": self._kill_kinds[name], "task_id": str(killed["task_id"]), "reason": "killed"}
            return [("finished", {**fields, "ended_by": "agent"})]
        exited = metadata.get("background_exit")
        if name in self._shell_exit_reporters and isinstance(exited, dict) and exited.get("task_id"):
            fields = {"kind": "shell", "task_id": str(exited["task_id"]), "reason": "exited"}
            return [("finished", {**fields, "exit_code": _int_or_none(exited.get("exit_code"))})]
        return []

    @staticmethod
    def notified(event: Event) -> list[dict[str, Any]]:
        """Finished fields for each task in a delivered notification event."""
        tasks = event.payload.get("tasks") or []
        if event.kind == EventKind.BACKGROUND_TASK_NOTIFIED:
            return [
                {
                    "kind": "shell",
                    "task_id": str(task.get("task_id", "")),
                    "reason": "exited",
                    "exit_code": _int_or_none(task.get("exit_code")),
                }
                for task in tasks
            ]
        if event.kind == EventKind.SUBAGENT_TASK_NOTIFIED:
            return [
                {
                    "kind": "explore",
                    "task_id": str(task.get("task_id", "")),
                    "reason": "completed",
                    "outcome": str(task.get("status", "")),
                    "answer_uri": str(task.get("uri", "")) if task.get("answer_persisted") else "",
                }
                for task in tasks
            ]
        if event.kind == EventKind.BACKGROUND_TASK_KILLED:
            return [
                {
                    "kind": _PUBLIC_KINDS.get(str(task.get("kind", "")), "shell"),
                    "task_id": str(task.get("task_id", "")),
                    "reason": "killed",
                    "ended_by": "host",
                    "exit_code": _int_or_none(task.get("exit_code")),
                }
                for task in tasks
                # A settling subagent kill has not confirmed the end yet.
                if task.get("settling") is not True
            ]
        return []
