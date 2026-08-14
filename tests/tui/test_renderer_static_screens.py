from __future__ import annotations

from rich.cells import cell_len

from austere.app.views import HistoryItemView, MessagesView, StatsView
from austere.tui.display import get_display
from austere.tui.screens import (
    print_banner,
    print_blank,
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


def test_consecutive_screens_are_separated_by_exactly_one_blank(recording_console):
    # Screens no longer print their own leading and trailing blanks: they take
    # the owed one on the way in and hand a new debt back on the way out (D21),
    # so two in a row cannot double-space and the first cannot lead with a blank.
    print_help()
    print_help()

    lines = recording_console.export_text().splitlines()
    assert lines[0].strip() != ""
    blanks = [index for index, line in enumerate(lines) if not line.strip()]
    assert len(blanks) == 1
    # The debt outlives the screen: whatever renders next settles it.
    assert get_display().owes_transcript_gap()


def test_user_echo_settles_the_blank_a_screen_left_owing(recording_console):
    # The echo is the first COMMITTED print after a slash screen, so it is what
    # settles the screen's debt (D21). The live region cannot stand in for it:
    # its blank is drawn inside the prompt_toolkit app, which patch_stdout
    # erases before anything reaches scrollback.
    print_help()
    print_user_message("hello")

    lines = recording_console.export_text().splitlines()
    assert "hello" in lines[-1]
    assert lines[-2].strip() == ""
    assert lines[-3].strip() != ""
    # And the echo hands the debt straight back on.
    assert get_display().owes_transcript_gap()


def test_print_blank_settles_the_debt_instead_of_stacking_on_it(recording_console):
    # The REPL's step separator is in the protocol too: one blank after a screen
    # (not two), and the debt is cleared so the next renderer adds none.
    print_help()
    print_blank()
    print_user_message("hello")

    lines = recording_console.export_text().splitlines()
    assert "hello" in lines[-1]
    assert lines[-2].strip() == ""
    assert lines[-3].strip() != ""


def test_notice_line_books_the_blank_for_the_screen_below_it(recording_console):
    # Startup order: a warning line, then the banner. The notice is a direct
    # print outside the block/stream protocols, so it has to book its own debt
    # — otherwise the banner's begin_screen finds nothing owed and glues onto
    # the warning (which is exactly what happened to `--tool-mode` fallbacks).
    print_info("sandbox mode unavailable; using host mode")
    print_banner("deepseek", "deepseek-chat")

    lines = recording_console.export_text().splitlines()
    assert "sandbox mode unavailable" in lines[0]
    assert lines[1].strip() == ""
    assert lines[2].strip() != ""


def test_messages_metadata_reads_as_key_value_fields(recording_console):
    # D10 landing: one metadata grammar across the slash screens — no arrow, no
    # Python list repr, no tool name glued to the kind.
    print_messages(
        MessagesView(
            items=(
                HistoryItemView(index=0, kind="message", role="assistant", tool_names=("read_file", "grep")),
                HistoryItemView(index=1, kind="tool_result", tool_name="read_file", tool_status="ok", text="def main"),
            )
        )
    )

    output = recording_console.export_text()
    assert "[0] assistant  tools=read_file,grep" in output
    assert "[1] tool  name=read_file  status=ok  def main" in output
    assert "→" not in output
    assert "['read_file'" not in output
