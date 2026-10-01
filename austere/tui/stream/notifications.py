"""后台任务、子代理、用户 kill 与定时提醒通知。

通知共享同一条纪律：事件由注入方在通知进入模型历史之后发射，所以气泡回答的是
「模型何时得知」；payload 防御性解析——事件可能来自旧库或异构 scope，畸形条目
跳过、绝不抛。live 与回放共用同一个 handler。
"""

from __future__ import annotations

from rich.text import Text

from austere.app.views import SubagentNoticeTask, WakeNoticeView, WakeTaskRow
from austere.core.runtime.event import Event, EventKind
from austere.tui import messages
from austere.tui.display import get_display
from austere.tui.layout import LABEL_SEP, display_tool_name
from austere.tui.screens import print_info, print_wake_notice
from austere.tui.stream.commit import print_tool_renderable
from austere.tui.stream.read_batch import _flush_read_only_batch
from austere.tui.tools import render_reminder_notice, render_subagent_notice, render_subagent_notice_details


def _on_reminder_notified(event: Event) -> None:
    rows = event.payload.get("reminders")
    if not isinstance(rows, list):
        return
    get_display().hide()
    _flush_read_only_batch()
    # Replay turn markers can leave a text tail that the tool-block outlet does not settle.
    get_display().flush_transcript_gap(include_text=True)
    invalidated = event.kind == EventKind.REMINDER_INVALIDATED
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("message"), str):
            continue
        if any(type(row.get(key, 0)) not in (int, str) for key in ("notifications_delivered", "max_notifications")):
            continue
        try:
            delivered = int(row.get("notifications_delivered", 0))
            limit = int(row.get("max_notifications", 1))
        except (TypeError, ValueError, OverflowError):
            continue
        if delivered < 0 or limit < 1:
            continue
        print_tool_renderable(
            render_reminder_notice(row, delivered=delivered, limit=limit, invalidated=invalidated),
            bullet_style="warning" if invalidated else "success",
        )


def _on_background_task_notified(event: Event) -> None:
    """后台任务退出通知气泡：live 与回放共用（事件由注入方在通知进入模型
    历史后发射，三条投递通道同一 kind）。payload 防御性解析——事件可能来自
    旧库或异构 scope，畸形条目跳过、绝不抛。"""
    get_display().hide()
    _flush_read_only_batch()
    # 气泡是独立块：tool tail 与 text tail（回放中 trailing_blank=False 的
    # turn 标记、mid-turn 的正文流）都补一个前导空行，空 tail 不补。
    get_display().flush_transcript_gap(include_text=True)
    tasks = event.payload.get("tasks")
    rows: list[WakeTaskRow] = []
    if isinstance(tasks, list):
        for task in tasks:
            if not isinstance(task, dict):
                continue
            try:
                exit_code = int(task.get("exit_code", 0))
            except (TypeError, ValueError):
                exit_code = 0
            rows.append(
                WakeTaskRow(
                    task_id=str(task.get("task_id", "") or ""),
                    command=str(task.get("command", "") or ""),
                    exit_code=exit_code,
                    explanation=str(task.get("explanation", "") or ""),
                )
            )
    print_wake_notice(WakeNoticeView(tasks=tuple(rows)))


def _on_subagent_task_notified(event: Event) -> None:
    """子代理完成通知块:live 与回放共用,payload 防御性解析(同
    _on_background_task_notified 的纪律:畸形条目跳过、绝不抛)。每个任务
    一个 explore 风格块,● 颜色随 status。"""
    get_display().hide()
    _flush_read_only_batch()
    get_display().flush_transcript_gap(include_text=True)
    tasks = event.payload.get("tasks")
    rows: list[SubagentNoticeTask] = []
    if isinstance(tasks, list):
        for task in tasks:
            if not isinstance(task, dict):
                continue
            cost = task.get("cost")
            rows.append(
                SubagentNoticeTask(
                    task_id=str(task.get("task_id", "") or ""),
                    status=str(task.get("status", "") or ""),
                    uri=str(task.get("uri", "") or ""),
                    task=str(task.get("task", "") or ""),
                    summary=str(task.get("summary", "") or ""),
                    cost=cost if isinstance(cost, dict) else {},
                    summary_truncated=task.get("summary_truncated")
                    if isinstance(task.get("summary_truncated"), bool)
                    else None,
                    answer_persisted=task.get("answer_persisted")
                    if isinstance(task.get("answer_persisted"), bool)
                    else None,
                )
            )
    if not rows:
        print_info(messages.text("stream.notify.subagent_finished"))
        return
    for row in rows:
        print_tool_renderable(
            render_subagent_notice(row),
            bullet_style="success" if row.status == "completed" else "danger",
            details=render_subagent_notice_details(row, run_id=event.run_id),
        )


def _on_background_task_killed(event: Event) -> None:
    """用户 kill 通知气泡:live 与回放共用(事件在 kill 通知注入模型历史后
    发射),payload 防御性解析(同 _on_background_task_notified 的纪律:
    畸形条目跳过、绝不抛)。这一行回答"模型何时得知",同时是成功 kill 在
    scrollback 里的记录——adapter 只在本气泡确定会及时到达时
    (BackgroundKillResult.notice_expected)才省掉按键时刻的回显。"""
    get_display().hide()
    _flush_read_only_batch()
    get_display().flush_transcript_gap(include_text=True)
    tasks = event.payload.get("tasks")
    printed = False
    if isinstance(tasks, list):
        for task in tasks:
            if not isinstance(task, dict):
                continue
            kind = str(task.get("kind", "") or "")
            # A shell task's explanation says why the command was started —
            # more use to the user here than the command, which scrolled past
            # with its call block. Falls back to the command (subagent notices,
            # and tasks from before the field existed).
            label = str(task.get("explanation", "") or "") or str(task.get("label", "") or "")
            uri = str(task.get("uri", "") or "")
            source = "Explore" if kind == "subagent" else display_tool_name("bash")
            # Scrollback content: wraps naturally, so the URI is never sheared
            # off the way a live-region row would clip it.
            line = Text()
            line.append(messages.text("stream.notify.killed_by_user"), style="warning")
            line.append(LABEL_SEP, style="muted")
            line.append(source, style="label.tool")
            if label:
                line.append(LABEL_SEP, style="muted")
                line.append(label, style="muted")
            if uri:
                # A shell URI is a fact (the log was snapshotted before the
                # kill); a subagent URI is a settling kill's "if it completed
                # anyway" pointer — the bubble must not overclaim.
                key = "stream.notify.answer_at" if kind == "subagent" else "stream.notify.output_saved_at"
                saved = f"{LABEL_SEP}{messages.text(key)} "
                line.append(saved, style="muted")
                line.append(uri, style="muted")
            print_tool_renderable(line, bullet_style="danger")
            printed = True
    if not printed:
        print_info(messages.text("stream.notify.background_killed"))
