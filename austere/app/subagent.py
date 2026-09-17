"""Spawn executor for the explore tool: builds and runs read-only subagents.

The core tool implementation (austere/core/tools/implementations/subagent/)
only knows the SubagentExecutor protocol; this module is the app-layer
implementation that assembles a full headless runtime per spawn. Known v1
limits, accepted by design
(doc/notes/implemented/2026-07-24-subagent_design.md §4/§9):

- Sub-run usage reaches the parent only via the tool result's
  display_metadata/journal data; it is not folded into the parent's /stats.
- The in-memory run store keeps no tool_output_store: oversized sub-run tool
  outputs evicted by microcompaction cannot be re-read by the subagent.
- The sub-run's tool journal is the null journal, so a crash leaves no
  sub-run trace; the parent journal's STARTED entry is handled by the
  existing crash-recovery notice. Read-only tools make this safe.
- Concurrent spawns in one batch each own an isolated runtime; progress
  lines may interleave, which is harmless.
- The sub-runtime deliberately does NOT inherit the parent's tool_mode or
  approval mode: it is always host + manual + the deny-continue interaction
  port. Even under a parent's approval="auto", an out-of-workspace read
  escalates past the sub-run's zero-approval surface and is denied before
  the tool ever executes — outside content never reaches the sub-LLM. The
  denial flows back to the sub-run as an observation and the run keeps
  going (issues/013: deny→stop is interactive-run semantics; an unattended
  run bounded by the wall clock must survive a rejected detour); only a run
  that still ends without a final answer refluxes as a partial result.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from austere.app.interactions import DENY_CONTINUE_USER_INTERACTION_PORT
from austere.app.settings_file import Settings
from austere.core.context.history_store import HistoryItemKind
from austere.core.context.runtime_reminders import (
    RuntimeReminder,
    ToolReminderProvider,
    sanitize_reminder_value,
)
from austere.core.runtime.event import Event
from austere.core.runtime.interrupts import InterruptStateKey
from austere.core.runtime.step import Step, Usage
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.provider import RiskLevel
from austere.core.tools.implementations.subagent import (
    SUBAGENT_TOOL_NAME,
    SubagentExecutor,
    SubagentOutcome,
    SubagentRequest,
    render_subagent_prompt,
)
from austere.core.tools.providers.filtered import ToolSelection

_LOG = logging.getLogger(__name__)

# The wall clock is the only spawn-specific bound: engine steps are graph
# nodes (gate/llm/tools each count one), a unit nobody can pick correctly and
# a poor cost proxy — one 200-step run measured 5M tokens in 3m15s, so the
# step cap always fired first and the timeout never applied. Sub-runs now
# inherit the generic max_steps runtime knob like any other runtime (unset by
# default). Hitting a bound is still a hard kill, but no longer a blind one:
# budget reminders (build_subagent_budget_reminder_provider) tell the model
# to wind down before the wall. The reflux carries only the run's final
# message — deliberately no salvage of mid-run narration, which real runs
# showed to be noise wearing a "findings" label; see
# issues/012-subagent-budget-wind-down.md.
DEFAULT_SUBAGENT_TIMEOUT_SECONDS = 1200.0
DEFAULT_SUBAGENT_MAX_CONCURRENT = 8


def resolve_subagent_max_concurrent(settings: Settings | None) -> int:
    entry = settings.subagent if settings is not None else None
    if entry is not None and entry.max_concurrent is not None:
        return entry.max_concurrent
    return DEFAULT_SUBAGENT_MAX_CONCURRENT


# Listing-layer read-only surface. Beyond the write/execution cuts this also
# drops ask_user_question (USER_INPUT would stall a headless run), web
# (NETWORK), and bash_kill (MANAGES_PROCESS). bash_output must be denied by
# name: its static risk is READS_FS, but without bash/run_in_background the
# sub-run has no tasks to read — it would be a dead tool inviting misuse.
# The task tools (SAFE) are denied by name too: they track user-visible work
# units, and an exploration is a single bounded task with no user — four
# dead schemas inviting misuse. Denying the spawn tool and skill by name is
# defensive only; both are cut structurally (the sub-runtime is built
# without a subagent executor and with skills_enabled=False).
SUBAGENT_TOOL_SELECTION = ToolSelection(
    allow_risks=frozenset({RiskLevel.SAFE, RiskLevel.READS_FS}),
    deny_names=frozenset(
        {
            SUBAGENT_TOOL_NAME,
            "bash_output",
            "skill",
            "task_create",
            "task_list",
            "task_get",
            "task_update",
        }
    ),
)

_EXPLORED_LINE_LIMIT = 100
_EXPLORED_MAX_LINES = 20

# Soft budget wind-down thresholds (issues/012). Constants by design, not
# settings: nobody can pick them better per-run than these defaults. The
# provider reads them through the module globals at call time — tests
# monkeypatch them for deterministic firing, so never capture them into a
# closure or default argument at build time.
_BUDGET_TIER1_FRACTION = 0.75
_BUDGET_TIER2_WALL_FRACTION = 0.90
_BUDGET_TIER1_NAME = "subagent_budget_wind_down"
_BUDGET_TIER2_NAME = "subagent_budget_finalize"


def build_subagent_spawn_executor(
    *,
    settings: Settings | None,
    parent_provider: str,
    parent_model: str | None,
    workspaces: Sequence[str],
    read_settings: bool = True,
    settings_file: str | Path | None = None,
    parent_selection: Callable[[], tuple[str, str | None]] | None = None,
) -> SubagentExecutor:
    """Build the spawn executor closure for one parent runtime.

    Deliberately does no resolution or construction here: provider/model/key
    resolution happens on first spawn, so a missing subagent API key never
    blocks parent-runtime construction (same deferral as the safety-review
    config in app.factory) and surfaces as an error tool result instead.
    """
    workspace_list = [str(path) for path in workspaces]

    async def execute(
        request: SubagentRequest,
        *,
        on_event: Callable[[Event], None] | None = None,
    ) -> SubagentOutcome:
        # Deferred import: factory imports this module to wire the executor
        # into runtimes, so a top-level import would be a module cycle.
        from austere.app.config import resolve_subagent_selection
        from austere.app.factory import HeadlessRuntimeConfig, build_headless_runtime

        selected_provider, selected_model = (
            parent_selection() if parent_selection is not None else (parent_provider, parent_model)
        )
        provider, model = resolve_subagent_selection(
            settings, parent_provider=selected_provider, parent_model=selected_model
        )
        entry = settings.subagent if settings is not None else None
        timeout_seconds = (
            entry.timeout_seconds
            if entry is not None and entry.timeout_seconds is not None
            else DEFAULT_SUBAGENT_TIMEOUT_SECONDS
        )

        started = time.monotonic()
        runtime = build_headless_runtime(
            HeadlessRuntimeConfig(
                provider=provider,
                model=model,
                workspace=workspace_list,
                tool_selection=SUBAGENT_TOOL_SELECTION,
                run_store="memory",
                # env_file stays unset: load_dotenv(override=True) would leak
                # into the parent's process environment.
                subagent_tool=False,
                # The explorer resident profile owns the sub-run's identity,
                # boundaries, and reporting rules; the per-spawn message
                # carries only TASK + OUTPUT CONTRACT.
                prompt_profile="explorer",
                # Minimal background endowment (2026-07-24-subagent_design.md
                # §6): the instruction band keeps environment facts + project
                # AGENTS.md only. Memory is user-preference context and its
                # write guidance is unactionable here; skills routinely
                # instruct write/execute actions a read-only surface denies.
                memory_enabled=False,
                skills_enabled=False,
                # Strict git scope: without it a workspace nested in a larger
                # repository lets default git calls walk up and expose
                # sibling content the read-only boundary promises to exclude.
                git_confine_to_workspace=True,
                # No vision gate: sub-run image artifacts live in the sub-run's
                # own memory store and could never reach the parent's context,
                # so read_file degrades to image metadata text here.
                tool_vision=False,
                read_settings=read_settings,
                settings_file=settings_file,
            )
        )
        try:
            await runtime.start(approval_callback=DENY_CONTINUE_USER_INTERACTION_PORT.request_tool_approval)
            # The reminder's wall clock must share its anchor with the
            # enforcement clock (the asyncio.timeout below), so it starts
            # here — after runtime build/start — not at `started`, which
            # anchors the spawn's total-cost duration instead.
            runtime.register_tool_reminder_provider(
                build_subagent_budget_reminder_provider(
                    runtime, started=time.monotonic(), timeout_seconds=timeout_seconds
                )
            )
            status: str = "completed"
            failure = ""
            timeout_failure = f"wall-clock limit {timeout_seconds:g}s"
            timeout_cm: asyncio.Timeout | None = None

            # expired() is the explicit "the deadline cancelled it" flag:
            # classification must not depend on the CancelledError surviving
            # the unwind (a finally that raises replaces it; a swallowed
            # cancel returns normally — both misreported as "partial" under
            # wait_for). Like wait_for, asyncio.timeout cancels only once, so
            # this fixes the timeout's classification, not its enforcement
            # against a sub-run that absorbs the cancel and keeps running.
            def _expired() -> bool:
                return timeout_cm is not None and timeout_cm.expired()

            try:
                async with asyncio.timeout(timeout_seconds) as timeout_cm:
                    await run_react(runtime, request, on_event)
                if _expired():
                    status, failure = "timeout", timeout_failure
            except TimeoutError:
                # The cancelled sub-run's runners record a misleading
                # "canceled" CANCEL_REASON — override with ours.
                status, failure = "timeout", timeout_failure
            except (KeyboardInterrupt, asyncio.CancelledError):
                # Parent stop/shutdown: must propagate before the broad
                # Exception arms; finally still closes the runtime.
                raise
            except RuntimeError as exc:
                if _expired():
                    status, failure = "timeout", timeout_failure
                else:
                    status = "partial"
                    reason = runtime.run.state.data.get(InterruptStateKey.CANCEL_REASON.value)
                    failure = str(reason or exc)
            except Exception as exc:
                if _expired():
                    status, failure = "timeout", timeout_failure
                else:
                    status, failure = "partial", f"{type(exc).__name__}: {exc}"
            return _outcome_from_run(runtime, status=status, failure=failure, started=started)
        finally:
            try:
                await runtime.close()
            except Exception:
                _LOG.warning("subagent runtime close failed", exc_info=True)

    async def run_react(runtime, request: SubagentRequest, on_event) -> None:
        from austere.app.runners import run_react_v2

        await run_react_v2(
            runtime,
            render_subagent_prompt(request),
            on_event=on_event,
            interactions=DENY_CONTINUE_USER_INTERACTION_PORT,
        )

    return execute


def build_subagent_budget_reminder_provider(
    runtime,
    *,
    started: float,
    timeout_seconds: float,
) -> ToolReminderProvider:
    """Budget wind-down reminders for one spawn (issues/012).

    The sub-run's only spawn-level budget is the wall clock, and its working
    context is bounded by the compaction line — but the model can see
    neither, so it explores full-tilt until the kill. Two escalating
    one-shot reminders supply the missing signal:

    - tier 1 (wind down): either clock crossed ``_BUDGET_TIER1_FRACTION`` —
      75% of the wall clock or of the context compaction line — or the
      context hit the line once (first eviction/compaction). One pressure
      event is routine, not terminal: eviction is the zero-LLM-cost first
      response and drops the level back to its watermark, so the run can
      keep working — it just needs to start consolidating. Water marks
      above the compaction line are deliberately not used: enforcement
      fires in the same gate step that crosses the line, so a post-batch
      reading can never show the crossing, and a single large tool batch
      can jump the whole band below it — the event covers both layouts.
    - tier 2 (finalize): the wall clock crossed
      ``_BUDGET_TIER2_WALL_FRACTION``, or the context hit its compaction
      line REPEATEDLY (two or more hits, counted by cycle — see
      ``_context_pressure_count``). Refilling the window faster than
      concluding is the runaway-exploration signature, and every further
      cycle loses more raw material; only then is "produce the final answer
      now" the right instruction — context pressure alone never hard-kills
      a run, the wall clock does.

    The engine calls the provider once per observation of a batch (after the
    WHOLE batch lands), so the fired-set doubles as batch dedup. Budget
    attributes are read at call time on purpose: ``runtime.start()`` clamps
    ``token_budget`` to the model's context window, and the threshold
    globals are monkeypatched by tests — neither works if this closure
    snapshots values at build time.
    """
    fired: set[str] = set()

    def provider(observation: ToolObservation) -> tuple[RuntimeReminder, ...]:
        if _BUDGET_TIER2_NAME in fired:
            return ()
        wall_fraction = 0.0
        if timeout_seconds > 0:
            wall_fraction = (time.monotonic() - started) / timeout_seconds
        wall_cause = f"about {int(wall_fraction * 100)}% of the {timeout_seconds:g}s wall-clock limit is used"
        pressure_events = _context_pressure_count(runtime.run)
        if wall_fraction >= _BUDGET_TIER2_WALL_FRACTION or pressure_events >= 2:
            # Tier 2 marks tier 1 as spent too: a "start converging" notice
            # arriving after "produce the final answer now" is stale noise.
            fired.update((_BUDGET_TIER1_NAME, _BUDGET_TIER2_NAME))
            trigger = (
                wall_cause
                if wall_fraction >= _BUDGET_TIER2_WALL_FRACTION
                else (
                    "your working context has hit its compaction line repeatedly — "
                    "raw material is being lost faster than you conclude"
                )
            )
            return (_budget_finalize_reminder(sanitize_reminder_value(trigger)),)
        if _BUDGET_TIER1_NAME in fired:
            return ()
        context_fraction = 0.0
        compact_line = int(runtime.token_budget * runtime.compact_threshold)
        if compact_line > 0:
            estimated = _latest_context_tokens(runtime.run.state.steps)
            if estimated > 0:
                context_fraction = estimated / compact_line
        causes = []
        if wall_fraction >= _BUDGET_TIER1_FRACTION:
            causes.append(wall_cause)
        if context_fraction >= _BUDGET_TIER1_FRACTION:
            causes.append(f"your working context is at about {int(context_fraction * 100)}% of its compaction line")
        elif pressure_events > 0:
            # Post-eviction the level reads back around its watermark, so the
            # water-mark cause misses exactly the runs that already hit the
            # line once; the event is the honest signal for those.
            causes.append("your working context hit its compaction line once — older tool output is being dropped")
        if not causes:
            return ()
        fired.add(_BUDGET_TIER1_NAME)
        return (_budget_wind_down_reminder(sanitize_reminder_value(" and ".join(causes))),)

    return provider


def _latest_context_tokens(steps: Sequence[Step]) -> int:
    # Parity with app.views._latest_context_step (deliberately not imported:
    # that is the slash-command view layer). gate/llm steps carry the
    # projected ContextWindow the model actually saw; a compact step's inputs
    # are the flat transcript and must never be read as a water level.
    # 校准值(provider 口径)优先:compact_line 是真实口径,分子分母才同单位。
    for step in reversed(steps):
        if step.node_id in ("gate", "llm"):
            if step.inputs.calibrated_tokens is not None:
                return step.inputs.calibrated_tokens
            return step.inputs.estimated_tokens
    return 0


def _context_pressure_count(run) -> int:
    # Counts compaction-line HITS, not durable items: a single hit whose
    # eviction did not save enough lands BOTH an EVICTION (from the gate
    # step) and a SUMMARY (from the compact step), and those two are
    # strictly adjacent in history — the gate's _persist_result appends
    # exactly the eviction marker, the compact step's first append is the
    # summary, and no other writer runs in between. So: every EVICTION is a
    # hit; a SUMMARY is a hit only when it does NOT immediately follow an
    # EVICTION (full compaction with nothing evictable). A second EVICTION
    # after a summary (the gate's compact_no_progress pass) is separated by
    # the post-summary reminders and counts as a fresh hit — a context the
    # summary itself could not shrink is the heaviest pressure there is.
    # Caps at 2: the provider only distinguishes "once" from "repeatedly".
    count = 0
    previous_kind: HistoryItemKind | None = None
    for item in run.history.items():
        if item.kind == HistoryItemKind.EVICTION:
            count += 1
        elif item.kind == HistoryItemKind.SUMMARY and previous_kind != HistoryItemKind.EVICTION:
            count += 1
        if count >= 2:
            return count
        previous_kind = item.kind
    return count


def _budget_wind_down_reminder(trigger: str) -> RuntimeReminder:
    return RuntimeReminder(
        name=_BUDGET_TIER1_NAME,
        content=(
            f"Budget notice: {trigger}. Start converging now: consolidate "
            "confirmed findings, stop opening new exploration threads, and "
            "be ready to deliver your final answer before the budget runs "
            "out — only a delivered final message flows back."
        ),
    )


def _budget_finalize_reminder(trigger: str) -> RuntimeReminder:
    return RuntimeReminder(
        name=_BUDGET_TIER2_NAME,
        content=(
            f"Budget critical: {trigger}. Stop exploring. Your next message "
            "must be the final answer in the exact shape the OUTPUT CONTRACT "
            "demands, built only from what you already confirmed; list "
            'anything unverified under "Open questions".'
        ),
    )


def _outcome_from_run(runtime, *, status: str, failure: str, started: float) -> SubagentOutcome:
    # Deferred import: keeps the app→api edge out of module import time
    # (austere.__init__ → api.client → app.factory → app.subagent would
    # otherwise touch api.results during partial initialization).
    from austere.api.results import result_from_run

    run = runtime.run
    sdk = result_from_run(run)
    if status == "completed" and (sdk.status != "completed" or not sdk.answer):
        # A run that stopped without a final answer (e.g. a denied call ended
        # the graph) must not flow back as an empty success.
        status = "partial"
        failure = failure or f"run ended with status={sdk.status} and no final answer"

    steps = run.state.steps
    usage = Usage(
        prompt_tokens=sum(step.usage.prompt_tokens for step in steps),
        completion_tokens=sum(step.usage.completion_tokens for step in steps),
        total_tokens=sum(step.usage.total_tokens for step in steps),
        cache_hit_tokens=sum(step.usage.cache_hit_tokens for step in steps),
        cache_miss_tokens=sum(step.usage.cache_miss_tokens for step in steps),
        cache_write_tokens=sum(step.usage.cache_write_tokens for step in steps),
    )
    return SubagentOutcome(
        status=status,  # type: ignore[arg-type]
        answer=sdk.answer,
        run_id=run.id,
        model=str(runtime.llm_config.get("model_name", "")),
        steps=len(steps),
        tool_call_count=len(sdk.tool_calls),
        duration_ms=int((time.monotonic() - started) * 1000),
        usage=usage,
        failure_reason=failure,
        explored=_explored_trail(sdk.tool_calls),
    )


def _explored_trail(tool_calls) -> tuple[str, ...]:
    lines = []
    for call in tool_calls:
        args = json.dumps(call.arguments, ensure_ascii=False, default=str)
        line = f"{call.name}({args})"
        if len(line) > _EXPLORED_LINE_LIMIT:
            line = line[: _EXPLORED_LINE_LIMIT - 1] + "…"
        # A non-ok call must not read as an executed one: with deny-continue
        # a denied call no longer implies a partial reflux, so the trail
        # itself has to carry the outcome. Appended after truncation so the
        # marker never gets clipped.
        if call.status and call.status != "ok":
            line += f" [{call.status}]"
        lines.append(line)
    if len(lines) > _EXPLORED_MAX_LINES:
        overflow = len(lines) - _EXPLORED_MAX_LINES
        lines = lines[:_EXPLORED_MAX_LINES] + [f"(+{overflow} more)"]
    return tuple(lines)
