from __future__ import annotations

import asyncio
import json
from dataclasses import asdict

from austere.core.runtime.event import Event, EventKind
from austere.core.tools.contracts.provider import RiskLevel, ToolCategory
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.execution_context import emit_tool_output_delta
from austere.core.tools.implementations.subagent.contracts import (
    SUBAGENT_TOOL_NAME,
    SubagentExecutor,
    SubagentOutcome,
    SubagentRequest,
)
from austere.core.tools.providers.local import LocalToolProvider

SUBAGENT_TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "task": {
            "type": "string",
            "description": (
                "Complete, self-contained exploration task. The subagent starts "
                "with zero context: include the relevant paths, names, and "
                "constraints, and state what is explicitly out of scope."
            ),
        },
        "expected_output": {
            "type": "string",
            "description": (
                "Output contract: the exact structure and granularity the answer "
                "must follow, e.g. 'file:line anchors, one line of responsibility "
                "each; unconfirmed points under an Open questions section; no "
                "narration'."
            ),
        },
    },
    "required": ["task", "expected_output"],
}

SUBAGENT_TOOL_DESCRIPTION = (
    "Spawn a read-only exploration subagent that investigates the codebase in "
    "its own separate context window and returns only the conclusions, keeping "
    "raw file contents out of your context.\n"
    "\n"
    "Use it when answering requires reading across many files but you will not "
    "need the raw content afterwards: locating every occurrence of a pattern, "
    "mapping how a subsystem works, or verifying a claim across the repository. "
    "Do not use it for a single known file, for code you are about to edit "
    "yourself, or for anything requiring writes, command execution, or user "
    "input — the subagent is strictly read-only (it can read files, grep, and "
    "list directories; it cannot write, run commands, access the network, ask "
    "the user, or spawn further subagents).\n"
    "\n"
    "The subagent starts cold with only your two arguments, so make `task` "
    "self-contained (paths, names, constraints, what is out of scope) and state "
    "a verifiable end state rather than an activity ('list all locations that "
    "…', not 'investigate …'). `expected_output` is the output contract: demand "
    "evidence anchors (file:line) at the granularity you need, plus an 'Open "
    "questions' section for anything it could not confirm — treat those as "
    "facts to triage, never guess them closed. Progress streams while it runs; "
    "on failure or timeout you get partial findings with the failure reason."
)


def build_subagent_provider(executor: SubagentExecutor) -> LocalToolProvider:
    provider = LocalToolProvider(provider_name="first_party")

    async def explore(task: str, expected_output: str) -> ToolResult:
        if not task.strip() or not expected_output.strip():
            return ToolResult(
                status="error",
                text=(
                    "both task and expected_output are required and must be "
                    "non-empty; expected_output is the output contract (structure "
                    "and granularity the subagent's answer must follow)."
                ),
            )
        request = SubagentRequest(task=task, expected_output=expected_output)
        try:
            # Awaited directly on the caller's task so a parent cancellation
            # reaches the sub-run; never wrap in create_task/shield/threads.
            outcome = await executor(request, on_event=_build_progress_forwarder())
        except (KeyboardInterrupt, asyncio.CancelledError):
            raise
        except Exception as exc:
            return ToolResult(
                status="error",
                text=(
                    f"subagent failed before producing results: "
                    f"{type(exc).__name__}: {exc}\n"
                    "Hint: check the 'subagent' section of setting.json "
                    "(provider/model/API key), or retry with a narrower task."
                ),
            )
        return _outcome_to_result(outcome)

    provider.register(
        SUBAGENT_TOOL_NAME,
        SUBAGENT_TOOL_DESCRIPTION,
        SUBAGENT_TOOL_SCHEMA,
        explore,
        risk=RiskLevel.READS_FS,
        category=ToolCategory.SUBAGENT,
    )
    return provider


def _outcome_to_result(outcome: SubagentOutcome) -> ToolResult:
    display_metadata = {
        "subagent": {
            "run_id": outcome.run_id,
            "status": outcome.status,
            "model": outcome.model,
            "steps": outcome.steps,
            "tool_calls": outcome.tool_call_count,
            "duration_ms": outcome.duration_ms,
            "usage": {
                "prompt_tokens": outcome.usage.prompt_tokens,
                "completion_tokens": outcome.usage.completion_tokens,
                "total_tokens": outcome.usage.total_tokens,
                "cache_hit_tokens": outcome.usage.cache_hit_tokens,
                "cache_miss_tokens": outcome.usage.cache_miss_tokens,
                "cache_write_tokens": outcome.usage.cache_write_tokens,
                "cache_hit_rate": outcome.usage.cache_hit_rate,
            },
        }
    }
    data = asdict(outcome)

    if outcome.status == "completed":
        # Success returns the answer alone: context economy is the point.
        return ToolResult(
            status="ok",
            text=outcome.answer,
            display_metadata=display_metadata,
            data=data,
        )

    if outcome.status == "error":
        return ToolResult(
            status="error",
            text=(
                f"subagent failed before producing results: {outcome.failure_reason}\n"
                "Hint: check the 'subagent' section of setting.json "
                "(provider/model/API key), or retry with a narrower task."
            ),
            error=outcome.failure_reason,
            display_metadata=display_metadata,
            data=data,
        )

    # Self-contained phrasing: failure_reason is free text from the executor,
    # so neither headline may depend on its grammatical shape.
    if outcome.status == "timeout":
        headline = f"[subagent timed out: {outcome.failure_reason}]"
    else:  # partial
        headline = f"[subagent did not finish: {outcome.failure_reason}]"
    body = outcome.answer.strip() or "(no draft answer was produced)"
    lines = [
        headline,
        "Partial findings below. Verify anchors before relying on them; "
        "re-spawn with a narrower task to fill the gaps.",
        "",
        body,
    ]
    if outcome.explored:
        lines += ["", f"Explored so far ({outcome.tool_call_count} tool calls):"]
        lines += [f"- {entry}" for entry in outcome.explored]
    return ToolResult(
        status="timeout" if outcome.status == "timeout" else "error",
        text="\n".join(lines),
        error=None if outcome.status == "timeout" else outcome.failure_reason,
        display_metadata=display_metadata,
        data=data,
    )


_PROGRESS_ARGS_LIMIT = 120
_PROGRESS_PAYLOAD_LIMIT = 200
_PROGRESS_HEARTBEAT_EVERY = 10


def _build_progress_forwarder():
    """把子 run 的关键事件转成父工具输出流的进度行。

    刻意不转发 TEXT_DELTA/THINKING_DELTA:那会把子 agent 全文灌进父输出流。
    """
    completed_nodes = 0

    def forward(event: Event) -> None:
        nonlocal completed_nodes
        if event.kind == EventKind.TOOL_CALL_STARTED:
            name = event.payload.get("name", "?")
            args = _compact_json(event.payload.get("arguments"), _PROGRESS_ARGS_LIMIT)
            emit_tool_output_delta("stdout", f"→ {name}({args})\n")
        elif event.kind == EventKind.TOOL_DENIED:
            emit_tool_output_delta("stdout", f"✗ denied: {event.payload.get('name', '?')}\n")
        elif event.kind == EventKind.NODE_FAILED:
            detail = _compact_json(event.payload, _PROGRESS_PAYLOAD_LIMIT)
            emit_tool_output_delta("stdout", f"! node failed: {detail}\n")
        elif event.kind == EventKind.NODE_COMPLETED:
            completed_nodes += 1
            if completed_nodes % _PROGRESS_HEARTBEAT_EVERY == 0:
                emit_tool_output_delta("stdout", f"… {completed_nodes} steps so far\n")

    return forward


def _compact_json(value: object, limit: int) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = repr(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"
