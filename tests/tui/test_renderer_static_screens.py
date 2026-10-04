from __future__ import annotations

from unittest import mock

from rich.cells import cell_len

from austere.app.views import HistoryItemView, MessagesView, StatsView
from austere.tui.console import create_console, set_console
from austere.tui.display import get_display
from austere.tui.layout import LABEL_SEP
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


def _hint_lines(console) -> list[str]:
    """横幅的提示行：既不是竖条块也不是空行的那些。"""
    return [line.rstrip() for line in console.export_text().splitlines() if line.strip() and not line.startswith("│")]


def test_help_is_neutral_but_banner_keeps_brand_accent(recording_console):
    print_help()
    help_output = recording_console.export_text(styles=True, clear=True)
    assert fg_sgr("accent") not in help_output
    assert fg_sgr("tool") not in help_output

    print_banner("deepseek-chat")
    assert fg_sgr("accent") in recording_console.export_text(styles=True)


def test_message_roles_are_neutral(recording_console):
    print_messages(
        MessagesView(
            items=(
                HistoryItemView(index=0, kind="message", role="user", text="prompt"),
                HistoryItemView(index=1, kind="message", role="assistant", tool_names=("read_file",)),
                HistoryItemView(index=2, kind="tool_result", tool_name="read_file", tool_status="ok", text="body"),
                HistoryItemView(index=3, kind="artifact", artifact_summary="attachment"),
            )
        )
    )
    output = recording_console.export_text(styles=True, clear=False)
    assert fg_sgr("accent") not in output
    assert fg_sgr("tool") not in output
    plain = recording_console.export_text()
    assert all(label in plain for label in ("user", "assistant", "tool", "artifact", "attachment"))


def test_banner_shows_model_and_reasoning_without_provider(recording_console):
    print_banner("openai/gpt-5.4-mini", reasoning="high")

    output = recording_console.export_text()
    assert "austere" in output
    assert "openai/gpt-5.4-mini" in output
    assert "high" in output
    assert "openrouter" not in output
    lines = [line for line in output.splitlines() if line]
    assert lines[0].startswith("│")
    assert not lines[0].startswith("  ")
    # 提示行与竖条块一样顶格，不吃 transcript 的 2 列边距。
    assert any(line.startswith("/help") for line in lines)


def test_banner_opens_with_a_blank_when_nothing_precedes_it(recording_console):
    # 横幅通常是会话第一次打印，紧挨着的是用户的 shell 提示行。此时没有欠账，
    # begin_screen 什么都不还，横幅会直接贴上去——这一行就是它自己要的呼吸。
    print_banner("deepseek-chat")

    lines = recording_console.export_text().splitlines()
    assert lines[0] == ""
    assert lines[1].startswith("│")


def test_banner_says_three_things_on_one_line(recording_console):
    print_banner("deepseek-chat")

    hints = _hint_lines(recording_console)
    assert len(hints) == 1
    entries = hints[0].split(LABEL_SEP)
    # 固定两条（求助 / 退出）+ 轮换一条：一堵墙会被整体略过，一条会被读完。
    assert len(entries) == 3
    assert entries[0] == "/help for commands"
    assert entries[1] == "/exit to quit"


def test_banner_tip_rotates_over_the_whole_pool(recording_console):
    from austere.tui.screens.banner import _BANNER_TIP_HINTS

    seen = set()
    for name in _BANNER_TIP_HINTS:
        with mock.patch("austere.tui.layout.text.random.choice", lambda pool, _n=name: _n):
            console = create_console(record=True, width=100, force_terminal=False)
            set_console(console)
            print_banner("deepseek-chat")
            # 认 `/help` 而不是缩进：屏级欠账会在上一轮之后留下一行空缩进。
            hint = next(line.strip() for line in console.export_text().splitlines() if "/help" in line)
        seen.add(hint.split(LABEL_SEP)[-1])
    # 池子里每一条都能上屏，且四条互不相同——轮换的意义就是几次会话走遍全池。
    assert len(seen) == len(_BANNER_TIP_HINTS)


def test_banner_never_advertises_the_esc_family(recording_console):
    # spinner 的 `esc stop` 在真正用得上的那一刻原样说一遍，横幅里是纯重复；
    # retract / rollback 随它退到 `/help` 的键位节。
    print_banner("deepseek-chat")

    assert "esc" not in recording_console.export_text()


def test_banner_hints_never_break_an_entry_across_lines(recording_console):
    # 窄终端上交给 Rich 自动换行会按词断，`ctrl+j newline` 被劈成两半、`·`
    # 孤零零留在行尾。装箱是按条目做的，宁可提前换行也不切开一条。
    recording_console.width = 34

    print_banner("deepseek-chat")

    hints = _hint_lines(recording_console)
    assert len(hints) > 1
    for line in hints:
        assert cell_len(line) <= recording_console.width
        assert not line.endswith(LABEL_SEP.rstrip())
    entries = {entry.strip() for line in hints for entry in line.split(LABEL_SEP)}
    assert "/help for commands" in entries
    assert "/exit to quit" in entries


def test_help_recommends_alt_v_for_windows_terminal(recording_console):
    print_help()

    output = recording_console.export_text()
    assert "alt+v / ctrl+v" in output
    assert "use alt+v in Windows Terminal" in output


def test_help_limits_shift_enter_support_and_keeps_fallback(recording_console):
    print_help()

    output = " ".join(recording_console.export_text().split())
    assert "shift+enter / ctrl+j" in output
    assert "shift+enter needs distinct terminal input" in output
    assert "ctrl+j is the fallback" in output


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
    # summary 是上下文管理产物，标签退居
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
            last_prompt_estimated_tokens=8990,
            calibration_ratio=1.1,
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
    assert "local_estimate=8,990" in output
    assert "calibration=1.10x" in output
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
    print_banner("deepseek-chat")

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
