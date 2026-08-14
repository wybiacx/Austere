from __future__ import annotations

from rich.cells import cell_len

from austere.app.views import HistoryItemView, MessagesView, StatsView
from austere.tui.screens import (
    print_banner,
    print_help,
    print_info,
    print_messages,
    print_stats,
    print_user_message,
)
from tests.helpers.tui_styles import fg_sgr


def test_banner_shows_model_and_reasoning_without_provider(recording_console):
    print_banner("openrouter", "openai/gpt-5.4-mini", reasoning="high")

    output = recording_console.export_text()
    assert "austere" in output
    assert "openai/gpt-5.4-mini" in output
    assert "high" in output
    assert "openrouter" not in output
    lines = [line for line in output.splitlines() if line]
    assert lines[0].startswith("│")
    assert not lines[0].startswith("  ")
    assert any(line.startswith("/help") for line in lines)


def test_help_recommends_alt_v_for_windows_terminal(recording_console):
    print_help()

    output = recording_console.export_text()
    assert "Alt+V / Ctrl+V" in output
    assert "use Alt+V in Windows Terminal" in output


def test_info_status_prints_without_transcript_margin(recording_console):
    print_info("loaded run: run_1")

    assert recording_console.export_text() == "loaded run: run_1\n"


def test_user_message_fills_line_before_wrapping_continuous_cjk(recording_console):
    recording_console.width = 48

    print_user_message("顺便修复一下 ask_user_question工具tui显示横线的时候最右边缩进有三列的问题")

    lines = recording_console.export_text().splitlines()
    assert lines[0].startswith("› 顺便修复一下 ask_user_question工具tui显示横线")
    assert lines[1].lstrip().startswith("的时候")
    assert all(cell_len(line) == recording_console.width for line in lines)


def test_messages_summary_label_is_muted_not_warning(recording_console):
    # C10 守卫：summary 是上下文管理产物（与 eviction 同族），标签退居
    # muted，不再借 warning 的琥珀。
    print_messages(MessagesView(items=(HistoryItemView(index=0, kind="summary", text="早前对话已压缩成摘要。"),)))

    ansi = recording_console.export_text(styles=True)
    summary_line = next(line for line in ansi.splitlines() if "summary" in line)
    assert fg_sgr("muted") + "summary" in summary_line
    assert fg_sgr("warning") not in summary_line


def test_print_stats_shows_last_reported_prompt_tokens(recording_console):
    print_stats(
        StatsView(
            run_id="run_1",
            steps=1,
            history_items=2,
            artifacts=0,
            summaries=0,
            total_tokens=12345,
            last_reported_prompt_tokens=8612,
            context_tokens=8177,
            compact_at_tokens=800000,
            context_overflow_tokens=0,
            token_budget=1000000,
            compact_threshold=0.8,
            cache_hit_tokens=80,
            cache_miss_tokens=20,
            cache_write_tokens=5,
            cache_hit_rate=0.8,
        )
    )

    output = recording_console.export_text()
    assert "usage tokens" in output
    assert "12,345" in output
    assert "last reported prompt tokens" in output
    assert "8,612" in output
    assert "cache hit rate" in output
    assert "80.0%" in output
    assert "hit=80" in output
    assert "miss=20" in output
    assert "write=5" in output
