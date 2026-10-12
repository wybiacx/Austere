"""SDK view of background tasks: listing, kill mapping and stream projection.

Everything here reads the existing registries and notification events; there
is no parallel task tracking. Public kinds are ``shell`` / ``explore``; the
session layer calls them ``shell`` / ``subagent``.
"""

from __future__ import annotations

from typing import Any

from austere.api.types import BackgroundTask, BackgroundTaskKind
from austere.app.runtime import AgentRuntimeV2
from austere.app.views import build_shell_task_rows, build_subagent_panel_rows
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
    # The panel rows keep finished records too; the list is running-only.
    explore = tuple(
        BackgroundTask("explore", row.task_id, row.task_brief, row.elapsed_seconds, row.latest_action)
        for row in build_subagent_panel_rows(runtime)
        if row.status == "running"
    )
    return shell + explore


def _int_or_none(value: Any) -> int | None:
    return value if type(value) is int else None


class BackgroundEventProjector:
    """Derive background-task stream events from one turn's runtime events.

    Started: the spawning tool call completed (explore result metadata, or the
    shell task registered under the call's invocation id). Finished: a
    completion / host-kill notification reached the agent, or one of the
    agent's own kill/output calls was observed to end a running task. The
    latter compares registry state across the call instead of parsing text.
    """

    def __init__(self, runtime: AgentRuntimeV2) -> None:
        self._runtime = runtime
        shell = execution_tool_name()
        self._shell_spawn = shell
        self._shell_ending = {f"{shell}_output", f"{shell}_kill"}
        # tool_call_id -> task_id observed running/unseen when the call started.
        self._watched: dict[str, tuple[BackgroundTaskKind, str]] = {}

    def started(self, payload: dict[str, Any]) -> None:
        name = payload.get("name")
        task_id = (payload.get("arguments") or {}).get("task_id")
        call_id = str(payload.get("tool_call_id", ""))
        if not isinstance(task_id, str) or not task_id:
            return
        if name in self._shell_ending:
            state = shell_background.task_state(task_id)
            if state is not None and not state.exit_notified:
                self._watched[call_id] = ("shell", task_id)
        elif name == SUBAGENT_KILL_TOOL_NAME:
            registry = self._runtime.subagent_registry
            if registry is not None and registry.status_of(task_id) == "running":
                self._watched[call_id] = ("explore", task_id)

    def completed(self, payload: dict[str, Any], *, step_id: str) -> list[tuple[str, dict[str, Any]]]:
        """Return ``(event, fields)`` pairs; event is ``started`` or ``finished``."""
        name = payload.get("name")
        call_id = str(payload.get("tool_call_id", ""))
        watched = self._watched.pop(call_id, None)
        if payload.get("status") != "ok":
            return []
        if name == SUBAGENT_TOOL_NAME:
            spawn = (payload.get("display_metadata") or {}).get("subagent_background")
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
        if watched is None:
            return []
        kind, task_id = watched
        if kind == "explore":
            registry = self._runtime.subagent_registry
            if registry is None or registry.status_of(task_id) != "killed":
                return []
            return [("finished", {"kind": "explore", "task_id": task_id, "reason": "killed", "ended_by": "agent"})]
        state = shell_background.task_state(task_id)
        if state is None:
            # The agent's kill removed the task from the registry.
            return [("finished", {"kind": "shell", "task_id": task_id, "reason": "killed", "ended_by": "agent"})]
        if state.exit_code is not None and state.exit_notified:
            fields = {"kind": "shell", "task_id": task_id, "reason": "exited", "exit_code": state.exit_code}
            return [("finished", fields)]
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
            ]
        return []
