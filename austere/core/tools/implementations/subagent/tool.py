from __future__ import annotations

import asyncio
import copy
import json
from dataclasses import asdict
from typing import TYPE_CHECKING

from austere.core.persistence.subagent_outputs import subagent_uri
from austere.core.runtime.event import Event, EventKind
from austere.core.tools.contracts.provider import RiskLevel, ToolCategory, ToolPlanning
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.execution_context import (
    emit_tool_output_delta,
    get_tool_execution_context,
)
from austere.core.tools.implementations.subagent.contracts import (
    SUBAGENT_TOOL_NAME,
    SubagentExecutor,
    SubagentOutcome,
    SubagentRequest,
)
from austere.core.tools.providers.local import LocalToolProvider

if TYPE_CHECKING:
    from austere.core.tools.implementations.subagent.background import SubagentTaskRegistry

SUBAGENT_KILL_TOOL_NAME = "subagent_kill"

# Base (sync-only) schema. run_in_background exists only on the background
# variant: without a registry the parameter is silently ignored, and a
# listed-but-inert parameter would misdescribe the tool.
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

SUBAGENT_TOOL_SCHEMA_BACKGROUND = copy.deepcopy(SUBAGENT_TOOL_SCHEMA)
SUBAGENT_TOOL_SCHEMA_BACKGROUND["properties"]["run_in_background"] = {
    "type": "boolean",
    "default": True,
    "description": (
        "Default true: spawn the subagent in the background and return a "
        "task id immediately; its completion is announced to you "
        "automatically — never poll or idle waiting for it. Set false to "
        "wait synchronously, only when you cannot continue this turn "
        "without the answer."
    ),
}

SUBAGENT_KILL_SCHEMA = {
    "type": "object",
    "properties": {
        "task_id": {
            "type": "string",
            "description": "Id of the background subagent task to stop, as returned by explore.",
        },
    },
    "required": ["task_id"],
}

_SUBAGENT_DESCRIPTION_BASE = (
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
    "facts to triage, never guess them closed."
)

# Sync-only runtimes (no background registry): the pre-background contract.
SUBAGENT_TOOL_DESCRIPTION_SYNC = (
    _SUBAGENT_DESCRIPTION_BASE
    + " Progress streams while it runs; on failure or timeout you get partial "
    "findings with the failure reason."
)

SUBAGENT_TOOL_DESCRIPTION_BACKGROUND = (
    _SUBAGENT_DESCRIPTION_BASE
    + "\n"
    "\n"
    "By default the subagent runs in the background: the call returns a task "
    "id immediately and you are notified automatically when it finishes — the "
    "notification carries its status, a summary, and the full answer at "
    "austere://subagent/<task-id>.md (read it with read_file when you need the "
    "details). Do NOT poll or idle waiting for it: keep working or end your "
    "turn. Spawn independent explorations together in one batch so they run in "
    "parallel; a spawn over the concurrency cap returns an error. Stop a task "
    "you no longer need with subagent_kill. Set run_in_background=false only "
    "when you cannot continue this turn without the answer: progress then "
    "streams while it runs, and on failure or timeout you get partial "
    "findings with the failure reason."
)


_TASK_BRIEF_LIMIT = 120


def _task_brief(task: str) -> str:
    brief = task.strip().splitlines()[0].strip()
    return brief if len(brief) <= _TASK_BRIEF_LIMIT else brief[: _TASK_BRIEF_LIMIT - 1] + "…"


def build_subagent_provider(
    executor: SubagentExecutor,
    *,
    registry: SubagentTaskRegistry | None = None,
) -> LocalToolProvider:
    provider = LocalToolProvider(provider_name="first_party")

    async def explore(task: str, expected_output: str, run_in_background: bool = True) -> ToolResult:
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
        # registry 为 None(嵌入方未接线后台设施)时静默回退同步路径,而不是
        # 报错:后台只是执行拓扑,不是能力差异。
        if run_in_background and registry is not None:
            return _spawn_background(request)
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

    def _spawn_background(request: SubagentRequest) -> ToolResult:
        assert registry is not None
        context = get_tool_execution_context()
        owner_run_id = context.run_id if context is not None else ""
        brief = _task_brief(request.task)
        task_id = registry.spawn(request, owner_run_id=owner_run_id, task_brief=brief)
        if task_id is None:
            return ToolResult(
                status="error",
                text=(
                    f"subagent concurrency limit ({registry.max_concurrent}) reached; "
                    "wait for a completion notification (or subagent_kill a task you "
                    "no longer need), then re-spawn."
                ),
            )
        uri = subagent_uri(task_id)
        # resume 后的 lost-subagent 扫描按 data["subagent_background"] 结构化
        # 识别真实 spawn(正文行可被同步答案原样引用,伪造不了 data 字段);
        # 首行标记只服务于模型与人的阅读。
        return ToolResult(
            status="ok",
            text=(
                f"[subagent task {task_id} started in background]\n"
                "It runs concurrently with your turn. You will be notified "
                "automatically when it completes — the notification carries its "
                f"status, a summary, and the full answer at {uri}. Do NOT poll or "
                "busy-wait for it: continue other work, spawn further "
                "explorations, or end your turn; the notification reaches you at "
                "the next opportunity."
            ),
            data={"subagent_background": {"task_id": task_id, "uri": uri}},
            display_metadata={"subagent_background": {"task_id": task_id, "task": brief}},
        )

    # Capability honesty: without a registry the background promise would be
    # a lie (the parameter is silently ignored and no notification ever
    # comes), so the sync variant carries neither the parameter nor the tale.
    provider.register(
        SUBAGENT_TOOL_NAME,
        SUBAGENT_TOOL_DESCRIPTION_BACKGROUND if registry is not None else SUBAGENT_TOOL_DESCRIPTION_SYNC,
        SUBAGENT_TOOL_SCHEMA_BACKGROUND if registry is not None else SUBAGENT_TOOL_SCHEMA,
        explore,
        risk=RiskLevel.READS_FS,
        category=ToolCategory.SUBAGENT,
    )

    if registry is not None:
        kill_registry = registry

        async def subagent_kill(task_id: str) -> ToolResult:
            context = get_tool_execution_context()
            caller_run_id = context.run_id if context is not None else ""
            ok, message = await kill_registry.kill(task_id, caller_run_id=caller_run_id)
            return ToolResult(status="ok" if ok else "error", text=message)

        provider.register(
            SUBAGENT_KILL_TOOL_NAME,
            "Stop a background exploration subagent task started by explore.",
            SUBAGENT_KILL_SCHEMA,
            subagent_kill,
            # Zero-approval: ownership is enforced in the implementation — it
            # only stops tasks this run spawned. Planner-unlisted like
            # bash_kill (MANAGES_PROCESS is outside the plan-mode surface);
            # completion notifications still deliver during plan mode.
            risk=RiskLevel.MANAGES_PROCESS,
            category=ToolCategory.SUBAGENT,
            planning=ToolPlanning(available=False),
        )
    return provider


def outcome_cost_metadata(outcome: SubagentOutcome) -> dict:
    """成本/元数据结构:同步结果的 display_metadata 与后台完成通知的
    display 事件 payload 共用,TUI 成本条两边渲染同一形状。"""
    return {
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


def _outcome_to_result(outcome: SubagentOutcome) -> ToolResult:
    display_metadata = {"subagent": outcome_cost_metadata(outcome)}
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


def outcome_to_text(outcome: SubagentOutcome) -> str:
    """一次结局的规范全文:与同步工具结果的正文完全同源。

    后台路径的落盘内容和完成 reminder 的取材都用它,保证模型无论走哪条
    路径看到的都是同一份文本,零漂移。
    """
    return _outcome_to_result(outcome).text


_PROGRESS_ARGS_LIMIT = 120
_PROGRESS_PAYLOAD_LIMIT = 200
_PROGRESS_HEARTBEAT_EVERY = 10


def progress_action(event: Event, completed_nodes: int) -> tuple[str, str] | None:
    """把子 run 的一个事件转成 (phase, 动作行),不值得展示时返回 None。

    同步路径(输出流进度行)与后台路径(SUBAGENT_PROGRESS 事件)共用这一
    份文案。刻意不处理 TEXT_DELTA/THINKING_DELTA:那会把子 agent 全文灌
    进父上下文/前端。
    """
    if event.kind == EventKind.TOOL_CALL_STARTED:
        name = event.payload.get("name", "?")
        args = _compact_json(event.payload.get("arguments"), _PROGRESS_ARGS_LIMIT)
        return ("tool_call", f"→ {name}({args})")
    if event.kind == EventKind.TOOL_DENIED:
        return ("denied", f"✗ denied: {event.payload.get('name', '?')}")
    if event.kind == EventKind.NODE_FAILED:
        detail = _compact_json(event.payload, _PROGRESS_PAYLOAD_LIMIT)
        return ("node_failed", f"! node failed: {detail}")
    if event.kind == EventKind.NODE_COMPLETED and completed_nodes % _PROGRESS_HEARTBEAT_EVERY == 0:
        return ("heartbeat", f"… {completed_nodes} steps so far")
    return None


def _build_progress_forwarder():
    """把子 run 的关键事件转成父工具输出流的进度行(同步路径)。"""
    completed_nodes = 0

    def forward(event: Event) -> None:
        nonlocal completed_nodes
        if event.kind == EventKind.NODE_COMPLETED:
            completed_nodes += 1
        line = progress_action(event, completed_nodes)
        if line is not None:
            emit_tool_output_delta("stdout", f"{line[1]}\n")

    return forward


def _compact_json(value: object, limit: int) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = repr(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"
