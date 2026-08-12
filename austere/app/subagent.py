"""Spawn executor for the explore tool: builds and runs read-only subagents.

The core tool implementation (austere/core/tools/implementations/subagent/)
only knows the SubagentExecutor protocol; this module is the app-layer
implementation that assembles a full headless runtime per spawn. Known v1
limits, accepted by design (doc/subagent_design.md §4/§9):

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
  approval mode: it is always host + manual + the DENY interaction port.
  Even under a parent's approval="auto", an out-of-workspace read escalates
  past the sub-run's zero-approval surface and is silently denied — the
  spawn then flows back as a partial result, not a stall.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from austere.app.interactions import DENY_USER_INTERACTION_PORT
from austere.app.settings_file import Settings
from austere.core.runtime.event import Event
from austere.core.runtime.interrupts import InterruptStateKey
from austere.core.runtime.step import Usage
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
# default). Hitting either bound is still a hard kill with no wind-down; see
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


def build_subagent_spawn_executor(
    *,
    settings: Settings | None,
    parent_provider: str,
    parent_model: str | None,
    workspaces: Sequence[str],
    read_settings: bool = True,
    settings_file: str | Path | None = None,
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

        provider, model = resolve_subagent_selection(
            settings, parent_provider=parent_provider, parent_model=parent_model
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
                # Minimal background endowment (subagent_design.md §6): the
                # instruction band keeps environment facts + project
                # AGENTS.md only. Memory is user-preference context and its
                # write guidance is unactionable here; skills routinely
                # instruct write/execute actions a read-only surface denies.
                memory_enabled=False,
                skills_enabled=False,
                # Strict git scope: without it a workspace nested in a larger
                # repository lets default git calls walk up and expose
                # sibling content the read-only boundary promises to exclude.
                git_confine_to_workspace=True,
                read_settings=read_settings,
                settings_file=settings_file,
            )
        )
        try:
            await runtime.start(approval_callback=DENY_USER_INTERACTION_PORT.request_tool_approval)
            status: str = "completed"
            failure = ""
            try:
                await asyncio.wait_for(
                    run_react(runtime, request, on_event),
                    timeout=timeout_seconds,
                )
            except TimeoutError:
                # wait_for cancels the sub-run, whose runners record a
                # misleading "canceled" CANCEL_REASON — override with ours.
                status, failure = "timeout", f"wall-clock limit {timeout_seconds:g}s"
            except (KeyboardInterrupt, asyncio.CancelledError):
                # Parent stop/shutdown: must propagate before the broad
                # Exception arms; finally still closes the runtime.
                raise
            except RuntimeError as exc:
                status = "partial"
                reason = runtime.run.state.data.get(InterruptStateKey.CANCEL_REASON.value)
                failure = str(reason or exc)
            except Exception as exc:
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
            interactions=DENY_USER_INTERACTION_PORT,
        )

    return execute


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
        lines.append(line)
    if len(lines) > _EXPLORED_MAX_LINES:
        overflow = len(lines) - _EXPLORED_MAX_LINES
        lines = lines[:_EXPLORED_MAX_LINES] + [f"(+{overflow} more)"]
    return tuple(lines)
