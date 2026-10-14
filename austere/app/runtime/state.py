"""Shared holders read by the runtime services at call time.

Services never keep their own reference to the run or to a store: clear,
load and rollback replace the run object, and embedders (and tests) may swap
a store after construction. Reading through these holders on every call keeps
late-bound callbacks (tool providers, reminder sources) pointed at the
current objects.
"""

from __future__ import annotations

from dataclasses import dataclass

from austere.core.context.history_store import HistoryStore
from austere.core.persistence import (
    PlanFileStore,
    RunStore,
    SubagentOutputStore,
    ToolOutputStore,
)
from austere.core.persistence.web_pages import WebPageStore
from austere.core.resources import AustereResourceResolver
from austere.core.runtime.run import Run
from austere.core.skills import SkillRegistry
from austere.core.tools.flow.journal import ToolInvocationJournal
from austere.core.tools.implementations.reminder import ReminderRegistry
from austere.core.tools.implementations.shell.bash_prefix_approval import BashApprovalPrefixStore
from austere.core.tools.implementations.subagent import SubagentTaskRegistry


class RunSlot:
    """The run the runtime currently drives; replaced wholesale, never mutated in place."""

    def __init__(self, run: Run) -> None:
        self._run = run

    @property
    def run(self) -> Run:
        return self._run

    @property
    def history(self) -> HistoryStore:
        return self._run.history

    def replace(self, run: Run) -> None:
        self._run = run


@dataclass
class RuntimeResources:
    """Stores and registries shared by several services; filled during assembly."""

    run_store: RunStore
    tool_journal: ToolInvocationJournal | None
    tool_output_store: ToolOutputStore | None
    web_page_store: WebPageStore
    plan_file_store: PlanFileStore
    subagent_output_store: SubagentOutputStore
    bash_approval_prefix_store: BashApprovalPrefixStore
    skill_registry: SkillRegistry
    subagent_registry: SubagentTaskRegistry | None = None
    reminder_registry: ReminderRegistry | None = None
    resource_resolver: AustereResourceResolver | None = None
