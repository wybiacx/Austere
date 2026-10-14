from __future__ import annotations

import asyncio
import copy
import json
import logging
import uuid
from dataclasses import asdict, replace
from typing import TYPE_CHECKING

from austere.core.persistence.subagent_outputs import subagent_uri
from austere.core.runtime.event import Event, EventKind
from austere.core.tools.contracts.provider import RiskLevel, ToolCategory
from austere.core.tools.contracts.result import PersistedToolOutput, ToolResult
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
    from austere.core.persistence.subagent_outputs import SubagentOutputStore
    from austere.core.tools.implementations.subagent.background import SubagentTaskRegistry

logger = logging.getLogger(__name__)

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
                "Complete, self-contained fact-finding task (paths, names, constraints, what is out of scope). "
                "Request evidence and code/data-flow tracing, not reviews, diagnoses, or recommendations."
            ),
        },
        "expected_output": {
            "type": "string",
            "description": (
                "Output contract for factual findings: specify structure, granularity, file:line evidence, "
                "and Open questions for unconfirmed facts. Do not request judgments or recommendations."
            ),
        },
        "task_summary": {
            "type": "string",
            "description": (
                "One short active-voice phrase naming what this exploration is about. Use the same "
                "language as the user's latest request. It is not sent to the subagent — it is how "
                "this exploration is labelled while it runs and after it reports back, so make it "
                "distinguishable from any other exploration running alongside it."
            ),
        },
    },
    "required": ["task", "expected_output", "task_summary"],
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
    "Spawn a read-only exploration subagent that gathers factual findings and "
    "evidence in its own separate context window, keeping raw file contents "
    "out of your context.\n"
    "\n"
    "Use it for cross-file fact collection: locating definitions and references, "
    "tracing call/data flow and branch conditions, or listing test inputs and "
    "assertions. Do not delegate reviews, correctness verdicts, bug classification, "
    "severity/risk ranking, root-cause diagnosis, prioritization, design choices, "
    "recommendations, or acceptance decisions. The main agent owns those judgments "
    "and must personally verify their critical evidence.\n"
    "\n"
    "Do not use it for a single known file, for code you are about to edit "
    "yourself, or for anything requiring writes, command execution, or user "
    "input — the subagent is strictly read-only (it can read files, grep, and "
    "list directories; it cannot write, run commands, access the network, ask "
    "the user, or spawn further subagents).\n"
    "\n"
    "The subagent starts cold with only `task` and `expected_output` "
    "(`task_summary` is a display label and never reaches it), so make `task` "
    "self-contained (paths, names, constraints, what is out of scope) and state "
    "a verifiable end state rather than an activity ('list all locations that "
    "…', not 'investigate …'). `expected_output` is the output contract: demand "
    "file:line evidence for each factual finding at the granularity you need, "
    "plus an 'Open questions' section for unconfirmed facts. No-match reports "
    "must state the search scope, not imply absence across unread material."
)

# Sync-only runtimes (no background registry): the pre-background contract.
SUBAGENT_TOOL_DESCRIPTION_SYNC = (
    _SUBAGENT_DESCRIPTION_BASE + " Progress streams while it runs; on failure or timeout you get partial "
    "findings with the failure reason."
)

SUBAGENT_TOOL_DESCRIPTION_BACKGROUND = (
    _SUBAGENT_DESCRIPTION_BASE + "\n"
    "\n"
    "By default the subagent runs in the background: the call returns a task "
    "id immediately and you are notified automatically when it finishes — the "
    "notification carries its status, a summary, and the full answer at "
    "austere://subagent/<task-id>.md (read it with read_file when you need the "
    "details). Do NOT poll or idle waiting for it: keep working or end your "
    "turn. Spawn independent explorations together in one batch so they run in "
    "parallel; a spawn over the concurrency cap returns an error. Set "
    "run_in_background=false only when you cannot continue this turn without "
    "the answer: progress then streams while it runs, and on failure or "
    "timeout you get partial findings with the failure reason."
)


TASK_BRIEF_LIMIT = 120

# Prefix of one tool-call line in the sub-run's progress stream. Public because
# the live box counts these lines into its head (`N tools`) and would silently
# count zero if the wording drifted; there must be exactly one literal.
#
# The full line grammar is `→ <tool name>(<arguments as JSON>)`, and the JSON is
# always parseable — a frontend reads the arguments back out to render the call
# in its own grammar (a frontend may draw a sub-run's read-only calls exactly like the
# main agent's own reads instead of showing raw JSON). Keep both halves intact
# when changing the wording.
SUBAGENT_TOOL_CALL_MARKER = "→ "


def _task_brief(task_summary: str) -> str:
    """The label every human-facing surface uses for one spawn.

    Whitespace collapses to a single line and the result is capped: displays,
    the completion notice, and the model-facing completion reminder all assume
    a bounded one-liner. The `task` argument is never a fallback here — it is
    required prose written for the subagent, and the schema requires the
    summary — but frontends keep one for replays of runs saved before this
    argument existed.
    """
    brief = " ".join(task_summary.split())
    return brief if len(brief) <= TASK_BRIEF_LIMIT else brief[: TASK_BRIEF_LIMIT - 1] + "…"


def build_subagent_provider(
    executor: SubagentExecutor,
    *,
    registry: SubagentTaskRegistry | None = None,
    output_store: SubagentOutputStore | None = None,
) -> LocalToolProvider:
    provider = LocalToolProvider(provider_name="first_party")

    async def explore(
        task: str,
        expected_output: str,
        task_summary: str = "",
        run_in_background: bool = True,
    ) -> ToolResult:
        # task_summary defaults instead of being positionally required so an
        # omitted key becomes this readable, retryable error rather than a
        # TypeError out of LocalToolProvider.invoke's func(**arguments).
        if not task.strip() or not expected_output.strip() or not task_summary.strip():
            return ToolResult(
                status="error",
                text=(
                    "task, expected_output and task_summary are all required and "
                    "must be non-empty; expected_output is the output contract "
                    "(structure and granularity the subagent's answer must "
                    "follow) and task_summary is one short phrase, in the user's "
                    "language, labelling this exploration in the UI."
                ),
            )
        request = SubagentRequest(task=task, expected_output=expected_output)
        # registry 为 None(嵌入方未接线后台设施)时静默回退同步路径,而不是
        # 报错:后台只是执行拓扑,不是能力差异。
        if run_in_background and registry is not None:
            return _spawn_background(request, _task_brief(task_summary))
        try:
            # Awaited directly on the caller's task so a parent cancellation
            # reaches the sub-run; never wrap in create_task/shield/threads.
            outcome = await executor(request, on_event=_build_progress_forwarder())
        except (KeyboardInterrupt, asyncio.CancelledError):
            raise
        except Exception as exc:
            # 对齐后台 _run 的纪律:执行器缺陷折叠成 error 结局,与正常结局
            # 走同一条 _outcome_to_result + 落盘路径。文案逐字节不变
            # (_outcome_to_result 的 error 分支拼的就是这个 failure_reason)。
            outcome = SubagentOutcome(
                status="error",
                answer="",
                failure_reason=f"{type(exc).__name__}: {exc}",
            )
        result = _outcome_to_result(outcome)
        if output_store is not None:
            _persist_sync_answer(result, output_store)
        return result

    def _spawn_background(request: SubagentRequest, brief: str) -> ToolResult:
        assert registry is not None
        context = get_tool_execution_context()
        owner_run_id = context.run_id if context is not None else ""
        task_id = registry.spawn(request, owner_run_id=owner_run_id, task_brief=brief)
        if task_id is None:
            return ToolResult(
                status="error",
                text=(
                    f"subagent concurrency limit ({registry.max_concurrent}) reached; "
                    "wait for a completion notification, then re-spawn."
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
            result = await kill_registry.kill(task_id, caller_run_id=caller_run_id)
            ok = result.status in ("killed", "already_killed")
            # Only a kill this call performed says so structurally; observers
            # must not infer the killer from the task's final status.
            metadata = {"background_kill": {"task_id": task_id}} if result.status == "killed" else {}
            return ToolResult(status="ok" if ok else "error", text=result.message, display_metadata=metadata)

        provider.register(
            SUBAGENT_KILL_TOOL_NAME,
            "Stop a background exploration subagent task started by explore.",
            SUBAGENT_KILL_SCHEMA,
            subagent_kill,
            # Zero-approval: ownership is enforced in the implementation — it
            # only stops tasks this run spawned.
            risk=RiskLevel.MANAGES_PROCESS,
            category=ToolCategory.SUBAGENT,
        )
    return provider


def outcome_cost_metadata(outcome: SubagentOutcome) -> dict:
    """成本/元数据结构:同步结果的 display_metadata 与后台完成通知的
    display 事件 payload 共用,前端成本显示两边渲染同一形状。"""
    return {
        "run_id": outcome.run_id,
        "status": outcome.status,
        "failure_reason": outcome.failure_reason,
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
                "Hint: check the 'subagent' section of the settings file "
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


def _persist_sync_answer(result: ToolResult, store: SubagentOutputStore) -> None:
    """同步结局落盘 austere://subagent/,语义对齐后台 _finish:所有 status
    都写(执行器异常已折叠成 error 结局)、run_id 缺失(无 tool execution
    context)跳过、写失败降级为 warning 且结果照常内联返回。落盘的
    result.text 与后台的 outcome_to_text 同源,两条路径的文件内容零漂移。

    答案 URI 支持后续 read_file 重读。文件在 rollback 时刻意保留
    (与后台路径一致),由 rollback 的
    prune 按 URI 命名空间显式跳过。
    """
    context = get_tool_execution_context()
    run_id = context.run_id if context is not None else ""
    if not run_id:
        return
    task_id = uuid.uuid4().hex[:12]
    try:
        path = store.write_text(run_id, task_id, result.text)
    except Exception:
        logger.warning("failed to persist sync subagent answer for task %s", task_id, exc_info=True)
        return
    uri = subagent_uri(task_id)
    result.output = replace(
        result.output,
        persisted=PersistedToolOutput(path=str(path), uri=uri, chars=len(result.text), sha256=""),
    )
    # outcome_cost_metadata 每次返回新 dict,原地加键不会泄漏进后台完成
    # 通知的 cost payload(那边在 reminder 时另行构建)。
    meta = result.display_metadata.get("subagent")
    if isinstance(meta, dict):
        meta["uri"] = uri


_PROGRESS_VALUE_LIMIT = 100
_PROGRESS_PAYLOAD_LIMIT = 200


def progress_action(event: Event) -> tuple[str, str] | None:
    """把子 run 的一个事件转成 (phase, 动作行),不值得展示时返回 None。

    同步路径(输出流进度行)与后台路径(SUBAGENT_PROGRESS 事件)共用这一
    份文案。刻意不处理 TEXT_DELTA/THINKING_DELTA:那会把子 agent 全文灌
    进父上下文/前端。NODE_COMPLETED 同样不产行:前端的 live 头行自己按
    SUBAGENT_TOOL_CALL_MARKER 累计工具调用数并每帧刷新,一条每 N 个节点
    才产生一次的进度文本只会与它读成两个数。
    """
    if event.kind == EventKind.TOOL_CALL_STARTED:
        name = event.payload.get("name", "?")
        args = _compact_arguments(event.payload.get("arguments"))
        return ("tool_call", f"{SUBAGENT_TOOL_CALL_MARKER}{name}({args})")
    if event.kind == EventKind.TOOL_DENIED:
        return ("denied", f"✗ denied: {event.payload.get('name', '?')}")
    if event.kind == EventKind.NODE_FAILED:
        detail = _compact_json(event.payload, _PROGRESS_PAYLOAD_LIMIT)
        return ("node_failed", f"! node failed: {detail}")
    return None


def _build_progress_forwarder():
    """把子 run 的关键事件转成父工具输出流的进度行(同步路径)。"""

    def forward(event: Event) -> None:
        line = progress_action(event)
        if line is not None:
            emit_tool_output_delta("stdout", f"{line[1]}\n")

    return forward


def _compact_arguments(value: object) -> str:
    """One tool call's arguments as bounded JSON that always parses.

    The bound clips long string VALUES rather than the serialized string:
    truncating the dump would produce invalid JSON exactly for the calls that
    make it long (deep absolute paths), and the line's readers parse it back
    (see SUBAGENT_TOOL_CALL_MARKER). Every argument on the sub-run's read-only
    surface is a scalar, so clipping them bounds the line at roughly
    keys × limit — looser than a whole-line cap, which is the trade for staying
    parseable. Every consumer clips to its own width, and only one line per
    running task is retained, so the slack costs bytes and nothing else.
    """
    if isinstance(value, dict):
        value = {key: _clip_progress_value(item) for key, item in value.items()}
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        # Still JSON — a string the reader can parse and reject as "not a
        # mapping", rather than a bare repr that breaks the grammar.
        return json.dumps(repr(value), ensure_ascii=False)


def _clip_progress_value(value: object) -> object:
    if isinstance(value, str) and len(value) > _PROGRESS_VALUE_LIMIT:
        return value[: _PROGRESS_VALUE_LIMIT - 1] + "…"
    return value


def _compact_json(value: object, limit: int) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = repr(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"
