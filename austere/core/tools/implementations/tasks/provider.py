from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

from austere.core.tools.contracts.provider import RiskLevel, ToolCategory, ToolPlanning
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.providers.local import LocalToolProvider

TASK_STATE_KEY = "tasks"
TASK_TOOL_NAMES = ("task_create", "task_list", "task_get", "task_update")
_UPDATE_STATUSES = ("pending", "in_progress", "completed", "deleted")

TASK_CREATE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "subject": {
            "type": "string",
            "description": (
                "Brief imperative title for one user-visible work unit, "
                "e.g. 'Fix login bug'."
            ),
        },
        "description": {
            "type": "string",
            "description": (
                "Specific outcome for this work unit; avoid using one umbrella task "
                "for a complex effort."
            ),
        },
        "activeForm": {
            "type": "string",
            "description": (
                "Present-continuous label shown while the task is in progress, "
                "e.g. 'Fixing login bug'. Defaults to the subject."
            ),
        },
        "metadata": {"type": "object", "description": "Optional free-form metadata."},
    },
    "required": ["subject", "description"],
    "additionalProperties": False,
}

TASK_LIST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}

TASK_GET_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"taskId": {"type": "string", "description": "Id of the task to fetch."}},
    "required": ["taskId"],
    "additionalProperties": False,
}

TASK_UPDATE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "taskId": {"type": "string", "description": "Id of the task to update."},
        "status": {
            "type": "string",
            "enum": list(_UPDATE_STATUSES),
            "description": "New status. 'deleted' permanently removes the task.",
        },
        "subject": {"type": "string", "description": "New title."},
        "description": {"type": "string", "description": "New description."},
        "activeForm": {"type": "string", "description": "New present-continuous label."},
        "owner": {
            "type": "string",
            "description": "Assign an owner. A task blocked by unfinished tasks cannot be claimed.",
        },
        "addBlocks": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "Task ids that cannot start until this task completes; use after "
                "creating tasks to link the dependency graph."
            ),
        },
        "addBlockedBy": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "Task ids that must complete before this task can start; use after "
                "creating tasks to link the dependency graph."
            ),
        },
        "metadata": {
            "type": "object",
            "description": "Merged into metadata; a key set to null is removed.",
        },
    },
    "required": ["taskId"],
    "additionalProperties": False,
}


class TaskToolset:
    """Per-run task list backed by ``RunState.data['tasks']``.

    The state provider returns the live ``run.state.data`` dict, so mutations
    persist with the run snapshot and survive resume.
    """

    def __init__(self, state_provider: Callable[[], dict[str, Any]]):
        self._state_provider = state_provider

    def _container(self) -> dict[str, Any]:
        data = self._state_provider()
        container = data.get(TASK_STATE_KEY)
        if not isinstance(container, dict):
            container = {"seq": 0, "items": {}}
            data[TASK_STATE_KEY] = container
        container.setdefault("seq", 0)
        if not isinstance(container.get("items"), dict):
            container["items"] = {}
        return container

    def _roster(self) -> list[dict[str, str]]:
        """Compact snapshot of the full task list for the TUI panel."""
        return [
            {"id": task["id"], "status": task["status"], "subject": task["subject"]}
            for task in self._container()["items"].values()
        ]

    def _ok(self, text: str, data: Any) -> ToolResult:
        """Successful result carrying the current task roster for the TUI panel."""
        return ToolResult(
            status="ok",
            text=text,
            data=data,
            provider_metadata={"tasks": self._roster()},
        )

    def task_create(
        self,
        subject: str,
        description: str,
        activeForm: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> ToolResult:
        subject = (subject or "").strip()
        description = (description or "").strip()
        if not subject:
            return ToolResult(status="error", text="subject is required.")
        if not description:
            return ToolResult(status="error", text="description is required.")
        container = self._container()
        container["seq"] += 1
        task_id = str(container["seq"])
        task = {
            "id": task_id,
            "subject": subject,
            "description": description,
            "activeForm": (activeForm or "").strip() or subject,
            "status": "pending",
            "owner": "",
            "blocks": [],
            "blockedBy": [],
            "metadata": dict(metadata) if isinstance(metadata, dict) else {},
        }
        container["items"][task_id] = task
        return self._ok(f"Created task {task_id}: {subject}", copy.deepcopy(task))

    def task_list(self) -> ToolResult:
        items = self._container()["items"]
        if not items:
            return self._ok("No tasks.", [])
        summaries: list[dict[str, Any]] = []
        lines: list[str] = []
        for task in items.values():
            summary = {
                "id": task["id"],
                "subject": task["subject"],
                "status": task["status"],
                "owner": task["owner"],
                "blockedBy": list(task["blockedBy"]),
            }
            summaries.append(summary)
            owner = f" owner={summary['owner']}" if summary["owner"] else ""
            blocked = f" blockedBy={summary['blockedBy']}" if summary["blockedBy"] else ""
            lines.append(f"[{task['id']}] ({task['status']}) {task['subject']}{owner}{blocked}")
        return self._ok("\n".join(lines), summaries)

    def task_get(self, taskId: str) -> ToolResult:
        items = self._container()["items"]
        task = items.get(str(taskId))
        if task is None:
            return ToolResult(status="error", text=self._not_found(taskId, items))
        return self._ok(self._render_task(task), copy.deepcopy(task))

    def task_update(
        self,
        taskId: str,
        status: str | None = None,
        subject: str | None = None,
        description: str | None = None,
        activeForm: str | None = None,
        owner: str | None = None,
        addBlocks: list[str] | None = None,
        addBlockedBy: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> ToolResult:
        container = self._container()
        items = container["items"]
        task_id = str(taskId)
        task = items.get(task_id)
        if task is None:
            return ToolResult(status="error", text=self._not_found(taskId, items))

        if status is not None and status not in _UPDATE_STATUSES:
            return ToolResult(
                status="error",
                text=f"invalid status '{status}'. Use one of: {', '.join(_UPDATE_STATUSES)}.",
            )

        if status == "deleted":
            self._remove_references(items, task_id)
            del items[task_id]
            return self._ok(f"Deleted task {task_id}.", {"id": task_id, "deleted": True})

        # Validate dependency references before mutating anything.
        new_blocked_by = [str(dep) for dep in (addBlockedBy or [])]
        new_blocks = [str(dep) for dep in (addBlocks or [])]
        for dep in new_blocked_by + new_blocks:
            if dep == task_id:
                return ToolResult(status="error", text="a task cannot block itself.")
            if dep not in items:
                return ToolResult(status="error", text=self._not_found(dep, items))

        # Dependency guard: claiming or starting requires all blockers completed.
        wants_claim = status == "in_progress" or (owner is not None and owner.strip() != "")
        if wants_claim:
            prospective = list(task["blockedBy"]) + new_blocked_by
            blocking = [
                dep
                for dep in prospective
                if items.get(dep) is not None and items[dep]["status"] != "completed"
            ]
            if blocking:
                return ToolResult(
                    status="error",
                    text=(
                        f"task {task_id} is blocked by unfinished task(s): {blocking}.\n"
                        "Hint: complete them before starting or claiming this task."
                    ),
                )

        if status is not None:
            task["status"] = status
        if subject is not None and subject.strip():
            task["subject"] = subject.strip()
        if description is not None and description.strip():
            task["description"] = description.strip()
        if activeForm is not None:
            task["activeForm"] = activeForm.strip()
        if owner is not None:
            task["owner"] = owner.strip()

        for dep in new_blocked_by:
            self._link(items, blocked=task_id, blocker=dep)
        for dep in new_blocks:
            self._link(items, blocked=dep, blocker=task_id)

        if isinstance(metadata, dict):
            meta = task["metadata"]
            for key, value in metadata.items():
                if value is None:
                    meta.pop(key, None)
                else:
                    meta[key] = value

        return self._ok(self._render_task(task), copy.deepcopy(task))

    @staticmethod
    def _link(items: dict[str, Any], *, blocked: str, blocker: str) -> None:
        if blocker not in items[blocked]["blockedBy"]:
            items[blocked]["blockedBy"].append(blocker)
        if blocked not in items[blocker]["blocks"]:
            items[blocker]["blocks"].append(blocked)

    @staticmethod
    def _remove_references(items: dict[str, Any], task_id: str) -> None:
        for task in items.values():
            if task_id in task["blockedBy"]:
                task["blockedBy"].remove(task_id)
            if task_id in task["blocks"]:
                task["blocks"].remove(task_id)

    @staticmethod
    def _not_found(task_id: Any, items: dict[str, Any]) -> str:
        known = ", ".join(items.keys()) or "(none)"
        return f"task '{task_id}' not found.\nHint: known task ids: {known}"

    @staticmethod
    def _render_task(task: dict[str, Any]) -> str:
        lines = [
            f"[{task['id']}] {task['subject']} ({task['status']})",
            f"description: {task['description']}",
        ]
        if task.get("activeForm"):
            lines.append(f"activeForm: {task['activeForm']}")
        if task.get("owner"):
            lines.append(f"owner: {task['owner']}")
        if task.get("blockedBy"):
            lines.append(f"blockedBy: {task['blockedBy']}")
        if task.get("blocks"):
            lines.append(f"blocks: {task['blocks']}")
        if task.get("metadata"):
            lines.append(f"metadata: {task['metadata']}")
        return "\n".join(lines)


# Task tracking is an execution concern: SAFE means approval-free, not
# side-effect free (task_create/task_update mutate RunState.data["tasks"], and
# task_update can delete tracked tasks), and even the read pair has no role
# while planning — the plan text carries the task breakdown, the tracker is
# populated after approval. Keeping all four out of plan mode keeps its
# read-only surface honest.
_EXECUTION_ONLY = ToolPlanning(available=False)


def build_tasks_provider(state_provider: Callable[[], dict[str, Any]]) -> LocalToolProvider:
    toolset = TaskToolset(state_provider)
    provider = LocalToolProvider(provider_name="first_party")
    provider.register(
        name="task_create",
        description=(
            "Create one user-visible work-unit task. For complex tracked work, create "
            "the known task list first, then link dependencies with task_update. "
            "Returns the created task with its generated id."
        ),
        parameters=TASK_CREATE_SCHEMA,
        func=toolset.task_create,
        risk=RiskLevel.SAFE,
        category=ToolCategory.BUILTIN,
        planning=_EXECUTION_ONLY,
    )
    provider.register(
        name="task_list",
        description=(
            "List all tasks with id, subject, status, owner, and blockedBy. Use to "
            "reuse existing tracked work, review progress, and pick the next "
            "unblocked task."
        ),
        parameters=TASK_LIST_SCHEMA,
        func=toolset.task_list,
        risk=RiskLevel.SAFE,
        category=ToolCategory.BUILTIN,
        planning=_EXECUTION_ONLY,
    )
    provider.register(
        name="task_get",
        description=(
            "Get full details of one task by id, including its blocks and blockedBy "
            "dependencies."
        ),
        parameters=TASK_GET_SCHEMA,
        func=toolset.task_get,
        risk=RiskLevel.SAFE,
        category=ToolCategory.BUILTIN,
        planning=_EXECUTION_ONLY,
    )
    provider.register(
        name="task_update",
        description=(
            "Update a task: change status (pending/in_progress/completed, or deleted "
            "to remove it), edit subject/description/activeForm/owner, add "
            "blocks/blockedBy dependencies after tasks are created, or merge metadata "
            "(a null value deletes a key). A task blocked by unfinished tasks cannot "
            "be set in_progress or claimed."
        ),
        parameters=TASK_UPDATE_SCHEMA,
        func=toolset.task_update,
        risk=RiskLevel.SAFE,
        category=ToolCategory.BUILTIN,
        planning=_EXECUTION_ONLY,
    )
    return provider
