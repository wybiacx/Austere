"""screens 族 — 静态 slash 屏与单行通知。

全部经 `austere.tui.screens` 的公开打印函数 + `austere/app/views` 视图模型。
时间戳一律固定（TZ 已钉 UTC）。
"""

from __future__ import annotations

from austere.app.views import (
    HistoryItemView,
    MessagesView,
    NodeTimingRow,
    RunRow,
    RunsView,
    StatsView,
    SummaryView,
    ToolRow,
    ToolsView,
    WakeNoticeView,
    WakeTaskRow,
)
from austere.tui import screens as renderer
from tests.helpers.tui_snapshot.harness import FIXED_TIME
from tests.helpers.tui_snapshot.registry import scenario


@scenario("banner", "screens")
def _banner():
    renderer.print_banner("deepseek", "deepseek-chat", mcp=True, reasoning="default")


@scenario("help", "screens")
def _help():
    renderer.print_help()


@scenario("messages", "screens")
def _messages():
    renderer.print_messages(
        MessagesView(
            items=(
                HistoryItemView(index=0, kind="message", role="user", text="帮我看看这个报错"),
                HistoryItemView(index=1, kind="message", role="assistant", tool_names=("read_file", "grep")),
                HistoryItemView(index=2, kind="tool_result", tool_name="read_file", tool_status="ok", text="def main"),
                HistoryItemView(index=3, kind="message", role="assistant", text="问题在超时配置。"),
                HistoryItemView(index=4, kind="summary", text="早前的对话已压缩成摘要。"),
                HistoryItemView(index=5, kind="artifact", artifact_summary="artifact_1: build log (12 KB)"),
                HistoryItemView(index=6, kind="eviction", text="[8 tool results evicted]"),
            )
        )
    )


@scenario("messages-single-item", "screens")
def _messages_single_item():
    # `history · N items` 曾是「恒复数」一族（n=1 读作 `1 items`）；收进计数
    # 格式化器后这一屏读 `history · 1 item`。
    renderer.print_messages(MessagesView(items=(HistoryItemView(index=0, kind="message", role="user", text="就一条"),)))


@scenario("tools-listing", "screens")
def _tools_listing():
    renderer.print_tools(
        ToolsView(
            tools=(
                ToolRow(name="read_file", provider="filesystem", risk="READS_FS", description="Read a file."),
                ToolRow(name="bash", provider="execution", risk="EXECUTES_CODE", description="Run a bash command."),
                ToolRow(name="mcp_lookup", provider="mcp", risk="UNKNOWN", description="External MCP tool."),
            )
        )
    )


@scenario("runs", "screens")
def _runs():
    renderer.print_runs(
        RunsView(
            runs=(
                RunRow(
                    run_id="run_20231114_a1b2c3",
                    graph_name="react",
                    status="paused",
                    current_node="human",
                    updated_at=FIXED_TIME,
                    summary="修复超时配置",
                    workspace="/ws/project",
                ),
                RunRow(
                    run_id="run_20231113_d4e5f6",
                    graph_name="react",
                    status="error",
                    current_node="tools",
                    updated_at=FIXED_TIME - 86400,
                    error="provider exploded",
                ),
            )
        )
    )


@scenario("runs-empty", "screens")
def _runs_empty():
    renderer.print_runs(RunsView(runs=()))


@scenario("stats", "screens")
def _stats():
    renderer.print_stats(
        StatsView(
            run_id="run_20231114_a1b2c3",
            steps=12,
            history_items=48,
            artifacts=2,
            summaries=1,
            total_tokens=123456,
            last_reported_prompt_tokens=45678,
            last_prompt_estimated_tokens=51000,
            calibration_ratio=1.1,
            context_tokens=52000,
            compact_at_tokens=96000,
            context_overflow_tokens=0,
            token_budget=128000,
            compact_threshold=0.75,
            cache_hit_tokens=30000,
            cache_miss_tokens=15678,
            cache_write_tokens=8000,
            cache_hit_rate=0.657,
            node_timings=(
                NodeTimingRow(node_id="llm", count=6, total_ms=42000, avg_ms=7000, max_ms=12345),
                NodeTimingRow(node_id="tools", count=6, total_ms=9999, avg_ms=1666, max_ms=3210),
            ),
        )
    )


@scenario("stats-overflow", "screens")
def _stats_overflow():
    renderer.print_stats(
        StatsView(
            run_id="run_20231114_a1b2c3",
            steps=30,
            history_items=200,
            artifacts=0,
            summaries=3,
            total_tokens=999999,
            last_reported_prompt_tokens=None,
            context_tokens=99000,
            compact_at_tokens=96000,
            context_overflow_tokens=3000,
            token_budget=128000,
            compact_threshold=0.75,
            steps_by_node={"llm": 15, "tools": 15},
        )
    )


@scenario("summary", "screens")
def _summary():
    renderer.print_summary(SummaryView(summary_id="sum_3", text="# 会话摘要\n\n- 修好了超时\n- 剩余：补测试"))


@scenario("summary-empty", "screens")
def _summary_empty():
    renderer.print_summary(SummaryView())


@scenario("wake-notice-single-ok", "screens")
def _wake_notice_single_ok():
    renderer.print_wake_notice(
        WakeNoticeView(tasks=(WakeTaskRow(task_id="b8bb766dc4b2", command="uv run pytest", exit_code=0),))
    )


@scenario("wake-notice-single-failed", "screens")
def _wake_notice_single_failed():
    renderer.print_wake_notice(
        WakeNoticeView(
            tasks=(
                WakeTaskRow(task_id="b8bb766dc4b2", command="npm run build", exit_code=2, explanation="构建前端产物"),
            )
        )
    )


@scenario("wake-notice-multi", "screens")
def _wake_notice_multi():
    renderer.print_wake_notice(
        WakeNoticeView(
            tasks=(
                WakeTaskRow(task_id="b8bb766dc4b2", command="uv run pytest", exit_code=0),
                WakeTaskRow(task_id="1f2e3d4c5b6a", command="npm run build", exit_code=2, explanation="构建前端"),
                WakeTaskRow(task_id="0a1b2c3d4e5f", command="sleep 999", exit_code=-15),
            )
        )
    )


@scenario("wake-notice-narrow-60", "screens", width=60)
def _wake_notice_narrow():
    renderer.print_wake_notice(
        WakeNoticeView(
            tasks=(
                WakeTaskRow(
                    task_id="b8bb766dc4b2",
                    command="uv run pytest tests/tui tests/core --maxfail=3 -q",
                    exit_code=0,
                    explanation="窄终端下命令位要按预算收缩并以省略号收尾",
                ),
            )
        )
    )


@scenario("wake-notice-empty", "screens")
def _wake_notice_empty():
    renderer.print_wake_notice(WakeNoticeView(tasks=()))


@scenario("info-error-lines", "screens")
def _info_error_lines():
    renderer.print_info("loaded run: run_20231114_a1b2c3")
    renderer.print_error("resume failed: snapshot schema too new")


@scenario("user-message-echo", "screens")
def _user_message_echo():
    renderer.print_user_message("帮我看看这个报错\n第二行是堆栈")
    renderer.print_user_message("单行反馈", label="feedback")
