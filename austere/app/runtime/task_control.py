"""用户侧后台任务 kill 编排:终止 + 残余输出落盘 + stash 用户 kill 通知。

模型侧 kill(bash_kill/subagent_kill 工具)的前提是发起者已知情,所以只
抑制完成通知;用户侧 kill 的前提相反——模型不知情,必须经 runtime-reminder
被告知。"终止 → persist → stash"收在一个 runtime 调用里完成,任何前端
(经 AgentSession.kill_background_task)都走同一条路径;通知信箱由
reminders.user_kill_reminders 在 begin_turn 与 tool-batch 双通道 drain。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from austere.core.persistence import subagent_uri
from austere.core.tools.implementations.shell import background as shell_background

if TYPE_CHECKING:
    from austere.app.runtime.core import AgentRuntimeV2

logger = logging.getLogger(__name__)

# 落盘不可用(内存 run store)或失败时,通知内联的残余输出尾部上限。
_INLINE_TAIL_MAX_CHARS = 2048

# ToolOutputStore 文件名 label;unique 键传 task_id,重复 kill 幂等覆盖。
_KILLED_OUTPUT_LABEL = "bash-killed"


@dataclass(frozen=True)
class UserKillNotice:
    """One user-initiated kill, waiting for the next injection point."""

    kind: Literal["shell", "subagent"]
    task_id: str
    # command (shell) or task brief (subagent).
    label: str
    # Shell only: the call's explanation, for the user-facing kill bubble. The
    # model-facing reminder keeps quoting `label` — the command is how the
    # model identifies the task.
    explanation: str = ""
    uri: str = ""
    inline_tail: str = ""
    exit_code: int | None = None


@dataclass(frozen=True)
class UserKillCommandOutcome:
    """Session-facing outcome; `message` is user-facing echo text."""

    status: Literal["ok", "noop", "not_found", "error"]
    message: str
    # Whether a kill notice actually reached the mailbox. A successful kill
    # whose notice was dropped (the run switched mid-kill) produces no
    # `Killed by user` bubble, so "ok" alone must not be read as "the user
    # will see this somewhere else".
    notice_stashed: bool = False


async def kill_background_task(rt: AgentRuntimeV2, kind: str, task_id: str) -> UserKillCommandOutcome:
    if kind == "shell":
        return await kill_shell_task(rt, task_id)
    if kind == "subagent":
        return await kill_subagent_task(rt, task_id)
    return UserKillCommandOutcome("error", f"unknown background task kind: {kind!r}")


async def kill_shell_task(rt: AgentRuntimeV2, task_id: str) -> UserKillCommandOutcome:
    # Captured before the awaits: clear/load/rollback can replace rt.run
    # while the kill is in flight, and both the persist target and the stash
    # must follow the run that owned the task, never the new timeline.
    run_id = rt.run.id
    # kill_task_for_user blocks (confirmation grace + log snapshot IO).
    result = await asyncio.to_thread(shell_background.kill_task_for_user, task_id, caller_run_id=run_id)
    if result.status == "already_exited":
        # The task finished on its own: its completion notification flows
        # untouched; a kill notice must not claim an exit the user did not
        # cause.
        return UserKillCommandOutcome(
            "noop",
            f"task '{task_id}' already exited; its completion notification is on the way",
        )
    if result.status != "killed":
        # not_found and not_owner fold into one answer on purpose: the user
        # surface only lists this run's tasks, so distinguishing "exists but
        # belongs to another run" would only confirm foreign task ids to
        # whoever guesses them. Same fold in kill_subagent_task below.
        return UserKillCommandOutcome("not_found", f"no such background task: '{task_id}'")
    uri, inline_tail = await asyncio.to_thread(_persist_residual_output, rt, run_id, task_id, result.log_text)
    stashed = _stash_notice(
        rt,
        run_id,
        UserKillNotice(
            kind="shell",
            task_id=task_id,
            label=result.command,
            explanation=result.explanation,
            uri=uri,
            inline_tail=inline_tail,
            exit_code=result.exit_code,
        ),
    )
    return UserKillCommandOutcome("ok", f"killed background task '{task_id}'", notice_stashed=stashed)


async def kill_subagent_task(rt: AgentRuntimeV2, task_id: str) -> UserKillCommandOutcome:
    registry = rt.subagent_registry
    if registry is None:
        return UserKillCommandOutcome("not_found", f"no such subagent task: '{task_id}'")
    # Captured before the await (the settle wait can take seconds); the stash
    # must follow the run that owned the task, never a new timeline.
    run_id = rt.run.id
    result = await registry.kill(task_id, caller_run_id=run_id)
    if result.status in ("killed", "settling"):
        # settling stashes too: the registry pre-marked the record notified,
        # so no completion notification can ever arrive — this notice is the
        # model's only way to learn the task is gone. The dict-keyed mailbox
        # dedupes a later retry that lands as "killed". A settling notice
        # carries the answer URI: the executor has not honored the cancel
        # yet, and if it finishes anyway the registry's _finish still writes
        # the answer file (then silently sheds the moot outcome) — the
        # reminder must not flatly claim nothing was preserved.
        uri = subagent_uri(task_id) if result.status == "settling" else ""
        stashed = _stash_notice(
            rt, run_id, UserKillNotice(kind="subagent", task_id=task_id, label=result.task_brief, uri=uri)
        )
        message = (
            f"killed subagent task '{task_id}'"
            if result.status == "killed"
            else f"kill requested for subagent task '{task_id}'; it is still terminating"
        )
        return UserKillCommandOutcome("ok", message, notice_stashed=stashed)
    if result.status in ("already_completed", "already_killed"):
        return UserKillCommandOutcome("noop", result.message)
    # Same deliberate not_found/not_owner fold as the shell path above.
    return UserKillCommandOutcome("not_found", f"no such subagent task: '{task_id}'")


def _persist_residual_output(rt: AgentRuntimeV2, run_id: str, task_id: str, log_text: str) -> tuple[str, str]:
    """Residual output to disk; returns (uri, inline_tail), at most one non-empty.

    Same ordering discipline as the subagent registry's _finish: the notice
    is stashed only after the persist, so a URI in the notice always
    resolves. Persistence failing (or no store — memory run store) degrades
    to an inline tail; the content is never silently dropped. `run_id` is
    the caller's pre-await capture, so the file always lands under the run
    that owned the task.
    """
    if not log_text:
        return "", ""
    store = rt.tool_output_store
    if store is not None:
        try:
            stored = store.write_text(
                run_id=run_id,
                invocation_id=task_id,
                text=log_text,
                label=_KILLED_OUTPUT_LABEL,
            )
            return stored.uri, ""
        except Exception:
            logger.warning("failed to persist killed task output for %s", task_id, exc_info=True)
    return "", log_text[-_INLINE_TAIL_MAX_CHARS:]


def _stash_notice(rt: AgentRuntimeV2, run_id: str, notice: UserKillNotice) -> bool:
    """Stash the notice; False when it was dropped as belonging to a dead run."""
    if rt.run.id != run_id:
        # The kill outlived its run: clear/load/rollback ran during the await
        # windows (subagent settle, shell grace + persist IO), and
        # _reset_turn_notices already dropped that run's mailbox — the notice
        # must not resurrect into a timeline that never saw the task.
        logger.debug("dropping user-kill notice for %s: run switched mid-kill", notice.task_id)
        return False
    rt._user_kill_notices[(notice.kind, notice.task_id)] = notice
    return True
