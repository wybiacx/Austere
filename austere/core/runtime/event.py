from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class EventKind(StrEnum):
    # streaming deltas
    THINKING_DELTA = "thinking_delta"
    TEXT_DELTA = "text_delta"
    LLM_RETRYING = "llm_retrying"
    LLM_STREAM_INTERRUPTED = "llm_stream_interrupted"

    # Tool lifecycle
    TOOL_CALL_STARTED = "tool_call_started"
    TOOL_CALL_COMPLETED = "tool_call_completed"
    TOOL_DENIED = "tool_denied"
    APPROVAL_REQUIRED = "approval_required"
    TOOL_OUTPUT_DELTA = "tool_output_delta"
    POLICY_DECIDED = "policy_decided"
    SAFETY_REVIEWED = "safety_reviewed"
    TOOL_INVOCATION_STARTED = "tool_invocation_started"
    TOOL_INVOCATION_COMPLETED = "tool_invocation_completed"
    TOOL_INVOCATION_FAILED = "tool_invocation_failed"
    TOOL_INVOCATION_UNKNOWN = "tool_invocation_unknown"

    # Node lifecycle
    NODE_STARTED = "node_started"
    NODE_COMPLETED = "node_completed"
    NODE_FAILED = "node_failed"

    # Graph level
    PHASE_TRANSITION = "phase_transition"
    RUN_PAUSED = "run_paused"
    RUN_COMPLETED = "run_completed"
    # 每个图 turn 结束时由 app 层发射一次（step_id=="", node_id==""）。
    # payload 约定: {"duration_ms": int, "outcome": "ok"|"stopped"|"canceled"|"error"}；
    # ts 用构造默认的 time.time()——回放按 ts 排序定位该标记。
    TURN_FINISHED = "turn_finished"
    # /steer 输入在当前回合的安全边界写入 history 之后由注入方发射（run scope，
    # step_id==""、node_id==""）。payload 约定: {"steer_id": str, "text": str}。
    # 持久化；回放从 history 中带 steer 标记的 user 消息渲染，忽略本事件以免重复。
    USER_STEERED = "user_steered"
    # 后台任务退出通知注入模型历史时由注入方发射，紧跟注入完成之后。
    # 两种 scope：begin_turn/begin_wake_turn 通道为 run scope（step_id==""、
    # node_id==""），工具批次通道经 engine 的 emit 闭包为 step scope。
    # payload 约定: {"tasks": [{"task_id": str, "command": str,
    # "explanation": str, "exit_code": int}]}——与 austere.app.views.WakeTaskRow
    # 同构；TUI live 与回放据此渲染气泡。explanation 是 UI-only 的人类可读
    # 说明，缺失（老任务）时消费方回落到 command。
    BACKGROUND_TASK_NOTIFIED = "background_task_notified"
    # 后台派生子代理的实时动作。live-only：绝不 append 进 run.events /
    # Step.events、绝不持久化，只经 SubagentTaskRegistry 的 progress
    # listener 直达前端（headless 无 listener 即丢弃）。step_id/node_id
    # 恒为空——它不属于任何 turn 的图执行。
    # payload 约定: {"task_id": str, "phase": "spawned"|"tool_call"|"denied"|
    # "node_failed"|"killing"|"finished"|"killed", "action": str}
    SUBAGENT_PROGRESS = "subagent_progress"
    # 子代理完成通知注入模型历史时由注入方发射，语义与 scope 约定同
    # BACKGROUND_TASK_NOTIFIED（run scope 或工具批次的 step scope）。
    # payload 约定: {"tasks": [{"task_id": str, "status": str, "uri": str,
    # "task": str, "summary": str, "cost": {...}}]}；持久化、回放渲染完成块。
    # Optional summary_truncated/answer_persisted distinguish an inline answer
    # from a saved-answer preview; older recordings omit both fields.
    SUBAGENT_TASK_NOTIFIED = "subagent_task_notified"
    # 用户主动 kill 的后台任务(bash/subagent)通知注入模型历史时发射，
    # 语义与 scope 约定同 BACKGROUND_TASK_NOTIFIED。payload 约定:
    # {"tasks": [{"kind": "shell"|"subagent", "task_id": str, "label": str,
    # "explanation": str, "uri": str, "exit_code": int|None}]}；持久化、回放
    # 渲染 kill 气泡。explanation 同 BACKGROUND_TASK_NOTIFIED 是 UI-only，
    # 缺失时回落到 label。exit_code 在 kill 的确认宽限内未观测到退出时为
    # None——消费方不得把它当作真实退出码。
    BACKGROUND_TASK_KILLED = "background_task_killed"

    # Session reminder delivery (run or tool-step scope), persisted for replay.
    # payload: {"reminders": [{"id", "message", "notifications_delivered",
    # "max_notifications", ...}]}; due rows also carry scheduled_due_at and
    # delivered_at (local-offset ISO 8601), plus is_final: bool. Invalidations
    # carry reason instead. Older events may omit the added due fields.
    REMINDER_DUE = "reminder_due"
    REMINDER_INVALIDATED = "reminder_invalidated"

    # Non-streaming fallback
    CONTENT = "content"


@dataclass
class Event:
    run_id: str
    step_id: str
    node_id: str
    kind: EventKind
    payload: dict[str, Any] = field(default_factory=dict)
    ts: float = field(default_factory=time.time)
