from __future__ import annotations

from collections.abc import Callable
from typing import Any

from austere.core.persistence.plan_file import (
    PLAN_URI_PREFIX,
    PlanFileStore,
    normalize_plan_file_name,
    plan_uri,
)
from austere.core.runtime.plan import (
    activate_plan_mode,
    deactivate_plan_mode,
    get_plan_file,
    is_plan_active,
    mark_plan_entry_used,
    plan_entry_used,
    set_plan_file,
)
from austere.core.tools.contracts.preview import ToolPreview
from austere.core.tools.contracts.provider import RiskLevel, ToolCategory
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.implementations.filesystem.replace import (
    _MAX_PERSISTED_DIFF_CHARS,
    _describe_mismatch,
    _unified_file_diff,
    _validate_replace_args,
)
from austere.core.tools.providers.local import LocalToolProvider

ENTER_PLAN_MODE_TOOL = "enter_plan_mode"
EXIT_PLAN_MODE_TOOL = "exit_plan_mode"
WRITE_PLAN_TOOL = "write_plan"
UPDATE_PLAN_TOOL = "update_plan"

# Tools that only make sense while the plan flag is active. Single source of
# truth for the executor's inactive-mode denial and the tool-selection
# exemption. Their schemas remain listed across planning transitions.
PLAN_MODE_ONLY_TOOLS = frozenset({EXIT_PLAN_MODE_TOOL, WRITE_PLAN_TOOL, UPDATE_PLAN_TOOL})

ENTER_PLAN_MODE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "task": {
            "type": "string",
            "description": (
                "The task to plan, stated as a self-contained request: the goal, "
                "known constraints, and any decisions already made. The conversation "
                "remains available; this text anchors the plan."
            ),
        },
    },
    "required": ["task"],
    "additionalProperties": False,
}

EXIT_PLAN_MODE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}

WRITE_PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "content": {
            "type": "string",
            "description": (
                "The full plan document, in Markdown. Replaces the plan file's "
                "current content; use update_plan for incremental revisions."
            ),
        },
        "name": {
            "type": "string",
            "description": (
                "Plan file name for this planning session — short, descriptive "
                "kebab-case, e.g. plan-fix-auth.md ('.md' is appended if "
                "missing). Name it on the first write; later writes without a "
                "name keep revising this session's file."
            ),
        },
    },
    "required": ["content"],
    "additionalProperties": False,
}

UPDATE_PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "old_string": {
            "type": "string",
            "description": "The exact text to replace in this session's plan file.",
        },
        "new_string": {
            "type": "string",
            "description": "The replacement text (must differ from old_string).",
        },
        "replace_all": {
            "type": "boolean",
            "description": "Replace every occurrence of old_string (default false).",
        },
    },
    "required": ["old_string", "new_string"],
    "additionalProperties": False,
}


class PlanModeToolset:
    """Agent-facing entry into and exit out of persistent plan mode.

    The state provider returns the live ``run.state.data`` dict. Plans are
    drafted into named files under ``austere://plans/``; a run may hold
    several. Each activation carries a plan-file POINTER (``plan["file"]``),
    not file ownership: the pointer starts empty, a successful ``write_plan``
    binds it to its target — a new auto-named file, or an existing file the
    model explicitly named (rewriting it is intentional, e.g. to revise a
    previous plan) — and ``exit_plan_mode``/``update_plan``/the approval
    preview read only the pointed file. Resetting the pointer on activation
    is the mechanical guarantee: stale content can never be submitted or
    previewed before the current session performs a successful ``write_plan``.
    ``exit_plan_mode`` is the review gate: its approval flows through the
    normal tool approval pipeline, and the approval display shows the plan
    file's current content via the preview channel. A denied call (with user
    feedback) never clears the flag.
    """

    def __init__(
        self,
        state_provider: Callable[[], dict[str, Any]],
        *,
        plan_files: PlanFileStore,
        current_run_id: Callable[[], str],
    ):
        self._state_provider = state_provider
        self._plan_files = plan_files
        self._current_run_id = current_run_id

    def enter_plan_mode(self, task: str = "") -> ToolResult:
        state = _StateView(self._state_provider())
        # stop_batch on every return upholds the description's promise that
        # every result this tool returns cancels the calls batched after it:
        # the model may batch side-effecting calls relying on plan review
        # gating them, so a denial or an empty task must not let those calls
        # run either. The one gap the promise excludes is raw arguments that
        # fail JSON parsing — ToolNode answers those before the provider is
        # reached and, as with any tool, does not stop the batch; that is why
        # the description and instruction tell the model to call this alone.
        if is_plan_active(state):
            return ToolResult(
                status="ok",
                text="Already in plan mode; continue planning and present the plan via exit_plan_mode.",
                data={"entered": False},
                display_metadata={"plan_entry": "already_active"},
                stop_batch=True,
            )
        task = (task or "").strip()
        if not task:
            return ToolResult(
                status="error",
                text="enter_plan_mode requires a non-empty 'task'.",
                stop_batch=True,
            )
        if plan_entry_used(state):
            return ToolResult(
                status="denied",
                text=(
                    "Plan mode was already entered this turn; proceed with the work "
                    "directly or ask the user before planning again."
                ),
                stop_batch=True,
            )
        activate_plan_mode(state, task, entered_by="agent")
        mark_plan_entry_used(state)
        return ToolResult(
            status="ok",
            text=(
                "Entered plan mode. Use the available tools to investigate, reproduce, "
                "and validate assumptions under the current approval policy. Draft the "
                "plan with write_plan and submit it for review with exit_plan_mode. "
                "Entering plan mode does not authorize implementation; wait for plan "
                "approval or the user's explicit instruction to execute."
            ),
            data={"entered": True},
            stop_batch=True,
        )

    def write_plan(self, content: str = "", name: str = "") -> ToolResult:
        state = _StateView(self._state_provider())
        if not is_plan_active(state):
            return ToolResult(
                status="error",
                text="write_plan is only available while in plan mode.",
            )
        if not (content or "").strip():
            return ToolResult(status="error", text="write_plan requires non-empty 'content'.")
        run_id = self._current_run_id()
        try:
            target = self._resolve_write_target(state, run_id, name)
        except ValueError as exc:
            return ToolResult(status="error", text=f"Error: {exc}")
        before = self._plan_files.read_text(run_id, target) or ""
        self._plan_files.write_text(run_id, target, content)
        set_plan_file(state, target)
        uri = plan_uri(target)
        diff, _ = _unified_file_diff(before, content, uri, _MAX_PERSISTED_DIFF_CHARS)
        action = "rewrote" if before.strip() else "wrote"
        return ToolResult(
            status="ok",
            text=f"{action} {uri} ({len(content)} chars)",
            display_diff=diff,
        )

    def update_plan(self, old_string: str = "", new_string: str = "", replace_all: bool = False) -> ToolResult:
        state = _StateView(self._state_provider())
        if not is_plan_active(state):
            return ToolResult(
                status="error",
                text="update_plan is only available while in plan mode.",
            )
        error = _validate_replace_args(old_string, new_string)
        if error is not None:
            return ToolResult(status="error", text=error)
        target = get_plan_file(state)
        if not target:
            return ToolResult(
                status="error",
                text="No plan file for this planning session; draft it with write_plan first.",
            )
        run_id = self._current_run_id()
        content = self._plan_files.read_text(run_id, target)
        if content is None or not content.strip():
            return ToolResult(
                status="error",
                text="No plan file for this planning session; draft it with write_plan first.",
            )
        uri = plan_uri(target)
        count = content.count(old_string)
        if count == 0:
            hint = _describe_mismatch(content, old_string)
            suffix = f" Hint: {hint}" if hint else ""
            return ToolResult(
                status="error",
                text=f"Error: old_string not found in {uri}.{suffix}",
            )
        if count > 1 and not replace_all:
            return ToolResult(
                status="error",
                text=(
                    f"Error: old_string matches {count} locations in {uri}. "
                    "Provide more surrounding context to make it unique, or set "
                    "replace_all=true to replace every occurrence."
                ),
            )
        replaced = count if replace_all else 1
        updated = content.replace(old_string, new_string) if replace_all else content.replace(old_string, new_string, 1)
        self._plan_files.write_text(run_id, target, updated)
        diff, _ = _unified_file_diff(content, updated, uri, _MAX_PERSISTED_DIFF_CHARS)
        noun = "replacement" if replaced == 1 else "replacements"
        return ToolResult(
            status="ok",
            text=f"updated {uri} ({replaced} {noun})",
            display_diff=diff,
        )

    def exit_plan_mode(self, **_ignored: Any) -> ToolResult:
        # **_ignored tolerates a legacy-shaped call still passing `plan`: an
        # unexpected-kwarg TypeError would surface as an error result WITHOUT
        # stop_batch (the provider invoker synthesizes it), breaking this
        # tool's promise that every result cancels the calls batched after it.
        state = _StateView(self._state_provider())
        # Mirrors enter_plan_mode: every result stops the batch so nothing the
        # model batched after the review gate runs before the mode flip (or
        # the denial) is visible to it.
        if not is_plan_active(state):
            return ToolResult(
                status="error",
                text="Not in plan mode; exit_plan_mode is only available while planning.",
                stop_batch=True,
            )
        # The session pointer, not file existence, gates submission: a
        # previous session's plan file on disk must never be submittable
        # without a write_plan this session.
        target = get_plan_file(state)
        if not target:
            return ToolResult(
                status="error",
                text=("No plan has been written for this planning session; draft it with write_plan first."),
                stop_batch=True,
            )
        plan = self._plan_files.read_text(self._current_run_id(), target)
        if plan is None or not plan.strip():
            return ToolResult(
                status="error",
                text=("No plan has been written for this planning session; draft it with write_plan first."),
                stop_batch=True,
            )
        deactivate_plan_mode(state)
        # Actor-neutral on purpose: in `auto` approval mode the call is
        # approved by policy without a human reviewing the plan, so the text
        # must not claim the user did. Approval provenance stays recoverable
        # from the journal (manual approvals record approval_required before
        # the decision) and the policy_decided audit event's auto_approved
        # flag.
        return ToolResult(
            status="ok",
            text=(
                "Your plan was approved under the current approval policy. Plan mode "
                "is now off. The approved plan "
                f"is saved at {plan_uri(target)} — re-read it with read_file if it is "
                "no longer in context. Begin executing the approved plan now; do not "
                "re-plan unless the user asks. If the task tools are available, start "
                "by converting the plan's steps into tasks with task_create and work "
                "through them in order; otherwise follow the plan directly."
            ),
            # The approved plan document rides display_metadata (the UI-only
            # display channel): persisted with the observation, carried on the
            # completed event, and excluded from the LLM projection, so the
            # frontends can show what was approved on the unreviewed (auto approval)
            # path, where no review ever displayed it. display_diff is
            # not used (its contract is a unified diff, which this is not) and
            # neither is provider_metadata (reserved for provider protocol
            # data, which IS projected).
            display_metadata={"plan_document": plan},
            # data is journal-persisted and never LLM-projected: it carries
            # the approved file name so the execution reminder (live via the
            # engine's tool-reminder hook, and crash-replay re-injection) can
            # point at the plan without depending on the in-memory session
            # pointer surviving the crash window.
            data={"approved_file": target},
            stop_batch=True,
        )

    def preview_exit_plan_mode(self, **_ignored: Any) -> ToolPreview:
        """Approval display content for the plan review: this session's plan file.

        The exit call carries no plan text, so the reviewer sees the file's
        current content through the read-only preview channel (transient,
        never persisted). An unset session pointer surfaces as an error
        preview: approval happens BEFORE the tool function runs, so the display
        must warn about a stale/undrafted plan rather than display a previous
        session's file as if it were up for review."""
        state = _StateView(self._state_provider())
        target = get_plan_file(state)
        run_id = self._current_run_id()
        if not target:
            return ToolPreview(
                tool=EXIT_PLAN_MODE_TOOL,
                path="",
                kind="error",
                error="no plan has been written for this planning session",
            )
        path = self._plan_files.plan_path(run_id, target)
        plan = self._plan_files.read_text(run_id, target)
        if plan is None or not plan.strip():
            return ToolPreview(
                tool=EXIT_PLAN_MODE_TOOL,
                path=str(path),
                kind="error",
                error="no plan has been written for this planning session",
            )
        return ToolPreview(tool=EXIT_PLAN_MODE_TOOL, path=str(path), kind="create", content=plan)

    def _resolve_write_target(self, state: _StateView, run_id: str, name: str) -> str:
        """Pick write_plan's target file: explicit name > session pointer > auto.

        Auto-naming (plan-<n>.md) keeps an unnamed first draft working; the
        schema nudges the model toward a descriptive name instead.
        """

        name = (name or "").strip()
        if name:
            return normalize_plan_file_name(name)
        current = get_plan_file(state)
        if current:
            return current
        existing = set(self._plan_files.list_names(run_id))
        index = len(existing) + 1
        while f"plan-{index}.md" in existing:
            index += 1
        return f"plan-{index}.md"


class _StateView:
    """Adapts the raw ``run.state.data`` dict to the ``state.data`` shape the
    plan-state helpers expect."""

    __slots__ = ("data",)

    def __init__(self, data: dict[str, Any]):
        self.data = data


def build_plan_mode_provider(
    state_provider: Callable[[], dict[str, Any]],
    *,
    plan_files: PlanFileStore,
    current_run_id: Callable[[], str],
    enter_enabled: bool = True,
) -> LocalToolProvider:
    """Build the plan-mode provider.

    ``exit_plan_mode``, ``write_plan``, and ``update_plan`` are always
    registered — a mode the user can enter via ``/plan`` must always have its
    drafting surface and its exit — while agent-initiated entry
    (``enter_plan_mode``) is opt-out via ``enter_enabled`` (the
    ``--no-auto-plan`` kill switch).
    """

    toolset = PlanModeToolset(state_provider, plan_files=plan_files, current_run_id=current_run_id)
    provider = LocalToolProvider(provider_name="first_party")
    if enter_enabled:
        provider.register(
            name=ENTER_PLAN_MODE_TOOL,
            description=(
                "Enter a persistent planning phase: investigate with the available "
                "tools under the current approval policy, then draft a step-by-step "
                "plan in a named plan file for exit_plan_mode review. Implementation "
                "waits for approval or the user's explicit instruction to execute. Use "
                "it when the user explicitly asks for a plan "
                "or proposal, and for complex multi-step work spanning several files "
                "or with competing approaches worth weighing. Do not use it for "
                "simple or direct tasks. Already active calls succeed without resetting "
                "the planning session. Call it alone, not batched with other "
                "tools; every result this tool returns cancels the calls batched "
                "after it."
            ),
            parameters=ENTER_PLAN_MODE_SCHEMA,
            func=toolset.enter_plan_mode,
            risk=RiskLevel.SAFE,
            category=ToolCategory.BUILTIN,
        )
    provider.register(
        name=WRITE_PLAN_TOOL,
        description=(
            "Write the plan document to a named plan file under "
            f"{PLAN_URI_PREFIX}, replacing that file's content. Only available "
            "while in plan mode. Use it for the first draft (naming the file, "
            "e.g. plan-fix-auth.md) or a full rewrite; prefer update_plan for "
            "incremental revisions. Supplying an existing name intentionally "
            "rewrites that file; omit the name on the first write to auto-create "
            "a new plan-<n>.md. This session's exit_plan_mode submits only the "
            "file this session has written."
        ),
        parameters=WRITE_PLAN_SCHEMA,
        func=toolset.write_plan,
        risk=RiskLevel.SAFE,
        category=ToolCategory.BUILTIN,
    )
    provider.register(
        name=UPDATE_PLAN_TOOL,
        description=(
            "Replace exact text in this planning session's plan file. Only "
            "available while in plan mode, after write_plan has drafted the "
            "file. Mirrors update_file semantics: old_string must match "
            "exactly; multiple matches require replace_all=true. Use it to "
            "revise the plan incrementally instead of rewriting the whole "
            "document."
        ),
        parameters=UPDATE_PLAN_SCHEMA,
        func=toolset.update_plan,
        risk=RiskLevel.SAFE,
        category=ToolCategory.BUILTIN,
    )
    provider.register(
        name=EXIT_PLAN_MODE_TOOL,
        description=(
            "Present this planning session's plan file for review and exit plan "
            "mode. Only available while in plan mode, after the plan has been "
            "written with write_plan this session. Approval starts execution; a "
            "denial carries the reviewer's feedback (revise the plan file and "
            "call again) or returns to the conversation. Call it alone, not "
            "batched with other tools; every result this tool returns cancels "
            "the calls batched after it."
        ),
        parameters=EXIT_PLAN_MODE_SCHEMA,
        func=toolset.exit_plan_mode,
        preview=toolset.preview_exit_plan_mode,
        risk=RiskLevel.SAFE,
        category=ToolCategory.BUILTIN,
    )
    return provider
