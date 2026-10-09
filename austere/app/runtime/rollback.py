"""回滚辅助簇（G）与 subagent 丢失核销（I）。

``rollback`` / ``preview_rollback`` 的有序编排本体留在 core.py（顺序契约：
refresh_runtime_instructions 必须在 apply_rollback 之后、prune 与
checkpoint 写入之前，见 core 的编排注释）；这里只承载可独立的步骤。
:func:`stash_lost_subagent_notice` 写入 ``rt._lost_subagent_notice`` 信箱，
由 reminders 簇一次性 drain。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from austere.core.context.history_store import HistoryItemKind
from austere.core.llm.messages import llm_message_text
from austere.core.persistence import SUBAGENT_URI_PREFIX, RunCheckpoint, subagent_uri
from austere.core.tools.contracts.result import FilesystemEffectKind
from austere.core.tools.flow.journal import ToolInvocationStatus
from austere.core.tools.implementations.subagent import (
    SUBAGENT_KILL_TOOL_NAME,
    SUBAGENT_TOOL_NAME,
)
from austere.core.tools.providers import RiskLevel

if TYPE_CHECKING:
    from austere.app.runtime.core import AgentRuntimeV2

logger = logging.getLogger(__name__)

_PRE_START_TOOL_STATUSES = frozenset(
    {
        ToolInvocationStatus.PLANNED,
        ToolInvocationStatus.POLICY_DECIDED,
        ToolInvocationStatus.APPROVAL_REQUIRED,
        ToolInvocationStatus.APPROVED,
    }
)

# Resolution markers for the resume-time lost-subagent scan: completion
# reminders, kill results, and the lost notice itself each carry one stable
# text marker; wording is contract, locked by tests (the reminder wording
# lives in reminders.py — keep both sides in sync). Spawns are NOT text —
# they are identified structurally via ``ToolResult.data["subagent_background"]``
# (persisted by the codec), because a sync explore's answer body is arbitrary
# subagent prose that may quote the spawn line verbatim.
_SUBAGENT_RESOLVED_RES = (
    re.compile(r"subagent task '([0-9a-f]{12})'[^\n]*finished"),
    re.compile(r"\[killed subagent task '([0-9a-f]{12})'\]"),
    re.compile(r"subagent task '([0-9a-f]{12})' was lost"),
)


@dataclass(frozen=True)
class LostSubagentNotice:
    """Candidates captured during recovery, filtered again at delivery."""

    cause: Literal["restart", "rollback"]
    task_ids: tuple[str, ...]


def prune_tool_outputs_after(rt: AgentRuntimeV2, run_id: str, *, created_after: float) -> None:
    if rt.tool_output_store is None:
        return
    try:
        records = rt.tool_journal.records_for_run(run_id)
    except Exception as exc:
        logger.warning("Failed to inspect tool journal while pruning tool outputs for run %s: %s", run_id, exc)
        return
    for record in records:
        if record.created_at <= created_after or record.result is None:
            continue
        outputs = []
        persisted = record.result.output.persisted
        if persisted is not None and not (
            isinstance(persisted.uri, str) and persisted.uri.startswith(SUBAGENT_URI_PREFIX)
        ):
            # Explore answers deliberately outlive rollback, unlike execution logs.
            outputs.append(persisted.path)
        diff = record.result.display_metadata.get("diff_output")
        saved_diff = diff.get("persisted") if isinstance(diff, dict) else None
        if isinstance(saved_diff, dict):
            outputs.append(saved_diff.get("path"))
        for full_output_path in outputs:
            if not isinstance(full_output_path, str) or not full_output_path:
                continue
            try:
                rt.tool_output_store.delete_output_path(run_id, full_output_path)
            except Exception as exc:
                logger.warning(
                    "Failed to prune tool output %r for run %s during rollback: %s",
                    full_output_path,
                    run_id,
                    exc,
                )


def unknown_side_effects_after(rt: AgentRuntimeV2, checkpoint: RunCheckpoint) -> list[str]:
    records = rt.tool_journal.records_for_run(checkpoint.run_id)
    tracked_filesystem_invocations = _tracked_filesystem_invocation_ids_after(rt, checkpoint)
    unknown: list[str] = []
    for record in records:
        if record.created_at <= checkpoint.created_at:
            continue
        if record.status in _PRE_START_TOOL_STATUSES:
            continue
        if record.tool_name in {"write_file", "update_file"} and record.provider == "first_party":
            effect = record.result.filesystem_effect if record.result is not None else None
            if effect is not None and effect.kind == FilesystemEffectKind.TRACKING_FAILED:
                unknown.append(record.tool_name)
                continue
            if (
                (
                    effect is not None
                    and effect.kind
                    in {
                        FilesystemEffectKind.TRACKED,
                        FilesystemEffectKind.MEMORY_MUTATION,
                        FilesystemEffectKind.NO_CHANGE,
                    }
                )
                or record.invocation_id in tracked_filesystem_invocations
                or record.status in {ToolInvocationStatus.DENIED, ToolInvocationStatus.CANCELED}
            ):
                continue
            unknown.append(record.tool_name)
            continue
        if record.risk in {
            RiskLevel.MANAGES_PROCESS,
            RiskLevel.RUNS_CODE,
            RiskLevel.NETWORK,
            RiskLevel.DANGEROUS,
        }:
            unknown.append(record.tool_name)
            continue
        if record.risk == RiskLevel.WRITES_FS and record.provider != "first_party":
            unknown.append(record.tool_name)
    return sorted(set(unknown))


def _tracked_filesystem_invocation_ids_after(rt: AgentRuntimeV2, checkpoint: RunCheckpoint) -> set[str]:
    mutations = rt.run_store.list_workspace_mutations(checkpoint.run_id, after_sequence=checkpoint.sequence)
    return {
        mutation.invocation_id
        for mutation in mutations
        if mutation.tool_name in {"write_file", "update_file"} and mutation.invocation_id
    }


def history_spawned_subagent_ids(rt: AgentRuntimeV2) -> set[str]:
    """Task ids of the real background spawns in the current history.

    来源隔离:只认 spawn 结果里持久化的结构化 data["subagent_background"]
    ——同步 explore 的答案正文是子代理的任意散文(引用本仓库测试源码就会
    带上 spawn 行原文)、read_file/rg 读到含标记的文件、用户粘贴,都伪造
    不了结构化字段。spawn 标记在工具结果里(TOOL_RESULT,content 是
    ToolObservation),只扫 MESSAGE 会漏掉全部 spawn。
    """
    started: set[str] = set()
    for item in rt.history.items():
        if item.kind != HistoryItemKind.TOOL_RESULT:
            continue
        observation = item.content
        if getattr(observation, "tool_name", "") != SUBAGENT_TOOL_NAME:
            continue
        result = getattr(observation, "result", None)
        data = getattr(result, "data", None) if result is not None else None
        spawn = data.get("subagent_background") if isinstance(data, dict) else None
        task_id = str(spawn.get("task_id") or "") if isinstance(spawn, dict) else ""
        if task_id:
            started.add(task_id)
    return started


def stash_lost_subagent_notice(rt: AgentRuntimeV2, *, cause: Literal["restart", "rollback"] = "restart") -> None:
    """The spawn promise ("you will be notified") can outlive the delivery.

    After a restart the registry is gone; after a rollback the registry may
    have already delivered a notification the rollback erased from history
    (``mark_notified`` shed the body — it cannot be re-delivered). Either
    way the model would idle on the promise forever. Scan the restored
    history's stable markers (started − resolved = orphans) and stash a
    one-shot notice; answers that reached disk are pointed to instead of
    declared lost.
    """
    started = history_spawned_subagent_ids(rt)
    # 仍会正常送达的活任务(运行中/已完成未 drain)不算丢失。
    if rt.subagent_registry is not None:
        started -= rt.subagent_registry.deliverable_task_ids(rt.run.id)
    if not started:
        return
    # resolved 保持宽松(所有消息 + subagent 工具结果的正文标记),与
    # started 的结构化来源不对称:过匹配只可能压掉一条通知,且 id 必须
    # 先命中真实 started 才有意义,方向安全。完成/lost 标记在 reminder
    # 消息里(MESSAGE),kill 确认在 subagent_kill 的工具结果正文里。
    resolved_texts: list[str] = []
    for item in rt.history.items():
        if item.kind == HistoryItemKind.MESSAGE:
            resolved_texts.append(llm_message_text(item.content))
        elif item.kind == HistoryItemKind.TOOL_RESULT:
            observation = item.content
            if getattr(observation, "tool_name", "") not in (SUBAGENT_TOOL_NAME, SUBAGENT_KILL_TOOL_NAME):
                continue
            result = getattr(observation, "result", None)
            text = getattr(result, "text", "") if result is not None else ""
            if text:
                resolved_texts.append(text)
    joined = "\n".join(resolved_texts)
    resolved: set[str] = set()
    for pattern in _SUBAGENT_RESOLVED_RES:
        resolved.update(match.group(1) for match in pattern.finditer(joined))
    orphans = sorted(started - resolved)
    rt._lost_subagent_notice = LostSubagentNotice(cause, tuple(orphans)) if orphans else None


def lost_subagent_notice_text(rt: AgentRuntimeV2, notice: LostSubagentNotice) -> str:
    # A user kill can settle before rollback/load but reach its mailbox
    # afterward. Its authoritative receipt must replace the stale lost
    # candidate, while unrelated orphan notices still need delivery.
    task_ids = tuple(task_id for task_id in notice.task_ids if ("subagent", task_id) not in rt._user_kill_notices)
    if not task_ids:
        return ""
    # 措辞约束:行内 "was lost" 前缀是 _SUBAGENT_RESOLVED_RES 的稳定
    # resolution 标记,两种 cause 的措辞都必须保留它。
    if notice.cause == "rollback":
        # 覆盖两种被回滚掉的解决路径:完成通知被回滚(不会重投)与
        # kill 确认被回滚(任务早已终止),措辞不预设是哪一种。
        preamble = (
            "Background subagent task(s) were already settled when the conversation "
            "was rolled back — no completion notification will arrive for them:"
        )
        lost_by = "was lost by the rollback"
    else:
        preamble = (
            "Background subagent task(s) did not survive the session restart — no "
            "completion notification will arrive for them:"
        )
        lost_by = "was lost by a restart"
    lines = []
    for task_id in task_ids:
        if rt.subagent_output_store.exists(rt.run.id, f"{task_id}.md"):
            lines.append(
                f"- subagent task '{task_id}' {lost_by}, but its completed "
                f"answer survived: read it at {subagent_uri(task_id)} instead of waiting."
            )
        else:
            lines.append(
                f"- subagent task '{task_id}' {lost_by} before completing; "
                "re-spawn the exploration if it is still needed."
            )
    return preamble + "\n" + "\n".join(lines)
