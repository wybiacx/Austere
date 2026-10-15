"""replay 族 — `print_run_replay` 的两条分支。

event-backed 分支与现场共用 `on_event_v2`（含 TURN_FINISHED 的回放渲染——
现场被 adapter 拦截，两形态刻意不同，各自如实快照）；memory 分支渲染
ReplayMessage / ReplayToolResult 投影。
"""

from __future__ import annotations

from austere.app.replay import (
    ReplayApprovedPlan,
    ReplayEvent,
    ReplayMessage,
    ReplaySummary,
    ReplayToolResult,
    ReplayUserPrompt,
    ReplayView,
)
from austere.core.runtime.event import Event, EventKind
from austere.tui.console import get_console
from austere.tui.stream import print_run_replay
from tests.helpers.tui_events import _event
from tests.helpers.tui_replay_parity import render_parity
from tests.helpers.tui_snapshot.registry import scenario


def _turn_finished(duration_ms: int, outcome: str = "ok") -> Event:
    return Event(
        run_id="run-1",
        step_id="",
        node_id="",
        kind=EventKind.TURN_FINISHED,
        payload={"duration_ms": duration_ms, "outcome": outcome},
    )


@scenario("event-backed-full-turn", "replay", covers=("kind:TURN_FINISHED",))
def _event_backed_full_turn():
    arguments = {"file_path": "src/main.py"}
    bash_args = {"command": "uv run pytest -q", "explanation": "确认没回归"}
    entries = (
        ReplayUserPrompt(text="帮我看看这个报错"),
        ReplayEvent(_event(EventKind.TEXT_DELTA, text="先读一下相关文件。\n\n")),
        ReplayEvent(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="read_file", arguments=arguments)),
        ReplayEvent(
            _event(
                EventKind.TOOL_CALL_COMPLETED,
                node_id="tools",
                name="read_file",
                arguments=arguments,
                status="ok",
                text="",
            )
        ),
        ReplayEvent(_event(EventKind.TOOL_CALL_STARTED, node_id="tools", name="bash", arguments=bash_args)),
        ReplayEvent(
            _event(
                EventKind.TOOL_CALL_COMPLETED,
                node_id="tools",
                name="bash",
                arguments=bash_args,
                status="ok",
                text="42 passed in 3.21s\n[exit code: 0]",
                duration_ms=3210,
            )
        ),
        ReplayEvent(_event(EventKind.TEXT_DELTA, text="问题在超时配置，已经确认修复。\n\n")),
        ReplayEvent(_event(EventKind.RUN_PAUSED, node_id="llm")),
        ReplayEvent(_turn_finished(87000)),
        ReplayUserPrompt(text="下一轮：把配置改成 60 秒"),
        ReplayEvent(_event(EventKind.TEXT_DELTA, text="好的，这就改。\n\n")),
        ReplayEvent(_event(EventKind.RUN_PAUSED, node_id="llm")),
        ReplayEvent(_turn_finished(12000)),
    )
    print_run_replay(ReplayView(entries=entries, event_backed=True))


@scenario("event-backed-held-block-seal", "replay")
def _event_backed_held_block_seal():
    # 直接打印的条目（用户块）必须先封口事件流攥着的 call block。
    entries = (
        ReplayEvent(
            _event(
                EventKind.TOOL_CALL_STARTED,
                node_id="tools",
                name="explore",
                arguments={"task_summary": "查调用点"},
            )
        ),
        ReplayUserPrompt(text="被打断后的下一轮提问"),
    )
    print_run_replay(ReplayView(entries=entries, event_backed=True))


@scenario("event-backed-notice-and-plan", "replay")
def _event_backed_notice_and_plan():
    entries = (
        ReplayApprovedPlan(text="# 计划\n\n1. 建快照基线\n2. 清死代码"),
        ReplayEvent(
            _event(
                EventKind.BACKGROUND_TASK_NOTIFIED,
                tasks=[{"task_id": "b8bb766dc4b2", "command": "uv run pytest", "exit_code": 0}],
            )
        ),
        ReplaySummary(text="- 修好了超时\n- 剩余：补测试"),
    )
    print_run_replay(ReplayView(entries=entries, event_backed=True))


@scenario("memory-replay", "replay")
def _memory_replay():
    entries = (
        ReplayMessage(role="user", text="帮我看看这个报错"),
        ReplayMessage(role="assistant", text="先读一下相关文件。", tool_names=("read_file", "bash")),
        ReplayToolResult(
            tool_name="read_file",
            arguments={"file_path": "src/main.py"},
            display_arguments={"file_path": "src/main.py"},
            status="ok",
            text="def main(): ...",
        ),
        ReplayToolResult(
            tool_name="bash",
            arguments={"command": "uv run pytest -q"},
            display_arguments={"command": "uv run pytest -q"},
            status="error",
            text="3 failed\n[exit code: 1]",
            provider="execution",
            risk="EXECUTES_CODE",
            status_detail="failed",
        ),
        ReplayToolResult(
            tool_name="update_file",
            arguments={"file_path": "src/config.py", "old_string": "30", "new_string": "60"},
            display_arguments={"file_path": "src/config.py"},
            status="ok",
            text="updated src/config.py",
            display_diff=("--- src/config.py\n+++ src/config.py\n@@ -1,1 +1,1 @@\n-TIMEOUT = 30\n+TIMEOUT = 60\n"),
        ),
        ReplayMessage(role="assistant", text="改完了，超时已调到 60 秒。"),
        ReplaySummary(text="上一段对话的摘要。"),
    )
    print_run_replay(ReplayView(entries=entries, event_backed=False))


@scenario("memory-replay-empty", "replay")
def _memory_replay_empty():
    print_run_replay(ReplayView(entries=(), event_backed=False))


# One scripted conversation, rendered live and again after a cross-process
# restore of the same run: the visible record of live/replay drift.
@scenario("parity-live-vs-restored", "replay")
def _parity_live_vs_restored():
    render_parity(between=lambda: get_console().print("──── restored ────", margin=False))
