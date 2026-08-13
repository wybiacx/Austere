"""sheets 族 — 原语对照表：把格式化原语的全分支矩阵直接打进快照。

这些「表」让阶段 3（文本原语收敛）与阶段 9B（计数/时态统一）的差异一眼可读：
矩阵逐行列出输入 → 输出，收敛后 diff 直接显示哪个分支的输出变了。矩阵由源表
（`_READ_ONLY_TALLY_TENSE` 等）迭代生成，源表加词条时快照自动扩行。
"""

from __future__ import annotations

import os

from rich.text import Text

from austere.tui import display as tui_display
from austere.tui import renderer as tui_renderer
from austere.tui.adapter import _clip_to_width, _tool_count_segments
from austere.tui.console import get_console
from austere.tui.events import _background_clause, _shorten_display_path
from austere.tui.layout import (
    _READ_ONLY_TALLY_TENSE,
    display_tool_name,
    format_elapsed,
    read_only_tally_noun,
    read_only_tally_verb,
)
from austere.tui.tool_renderers import _compact_text
from tests.helpers.tui_snapshot.registry import scenario


def _line(text: str) -> None:
    get_console().print(Text(text, style="body"))


@scenario("counting-tense-matrix", "sheets", covers=("sheet:counting",))
def _counting_tense_matrix():
    labels = [*_READ_ONLY_TALLY_TENSE, "GitLog", "GitDiff", "SomeMcpTool"]
    for label in labels:
        for past in (False, True):
            for count in (1, 3):
                phrase = f"{read_only_tally_verb(label, past=past)} {count}{read_only_tally_noun(label, count)}"
                _line(f"{label:<12} past={int(past)} n={count} -> {phrase}")


@scenario("background-clause", "sheets", covers=("sheet:counting",))
def _background_clause_sheet():
    for explorations, commands in ((0, 0), (1, 0), (0, 1), (2, 1), (3, 2)):
        clause = _background_clause(explorations, commands) or "(empty)"
        _line(f"explorations={explorations} commands={commands} -> {clause}")


@scenario("chip-and-tool-counts", "sheets", covers=("sheet:counting",))
def _chip_and_tool_counts():
    # 状态栏 chip 的单复数写法（adapter._bottom_toolbar 内联规则的对照）。
    for count, key in ((1, "shell"), (2, "shell"), (1, "subagent"), (3, "subagent")):
        chip = f"{count} {key}" if count == 1 else f"{count} {key}s"
        _line(f"chip  n={count} {key:<9} -> {chip}")
    # `N tools` 段现状：没有单数形式（1 tools）。
    for count in (0, 1, 2):
        _line(f"tool-count n={count} -> {_tool_count_segments(count) or ['(empty)']}")


@scenario("duration-formats", "sheets", covers=("sheet:duration",))
def _duration_formats():
    for seconds in (0, 5, 59, 60, 87, 3599, 3661):
        _line(f"format_elapsed({seconds}) -> {format_elapsed(seconds)}")
    for ms in (999, 9999, 10000, 12345):
        _line(f"_format_duration_ms({ms}) -> {tui_renderer._format_duration_ms(ms)}")
    # 四种并存的时长格式并排（T3 现状证据）：
    _line(f"turn marker  87000ms -> {format_elapsed(87.0)}")
    _line("tool block   1234ms  -> 1234ms")
    _line(f"stats        12345ms -> {tui_renderer._format_duration_ms(12345)}")
    status = tui_display._stream_status_text("drafting", 1.23)
    _line(f"stream text  1.23s   -> {status.plain}")


@scenario("display-tool-name", "sheets", covers=("sheet:naming",))
def _display_tool_name_sheet():
    for raw in ("read_file", "grep", "rg", "bash", "git_log", "explore", "Write", "mcp_lookup"):
        _line(f"{raw:<12} -> {display_tool_name(raw)}")


@scenario("path-shortening", "sheets", covers=("sheet:paths",))
def _path_shortening():
    workspace_path = os.path.join(os.getcwd(), "src", "api", "handler.py")
    home_path = os.path.join(os.path.expanduser("~"), "notes.md")
    cases = [
        ("cwd file", workspace_path),
        ("cwd itself", os.getcwd()),
        ("home file", home_path),
        ("outside", "/opt/etc/config.toml"),
        ("relative", "src/api/handler.py"),
    ]
    for label, path in cases:
        _line(f"{label:<10} -> {_shorten_display_path(path)}")


@scenario("wake-status-text", "sheets")
def _wake_status_text_sheet():
    for exit_code in (0, 2, -15):
        _line(f"exit_code={exit_code:>3} -> {tui_renderer._wake_status_text(exit_code)}")


@scenario("ellipsis-and-clip", "sheets", covers=("sheet:truncation",))
def _ellipsis_and_clip():
    long_ascii = "x" * 30
    long_cjk = "宽字符文本" * 6
    # ASCII 省略号（_compact_text）与 Unicode …（_clip_to_width）并存的现状（T1/T2）。
    _line(f"_compact_text(30x, limit=20)  -> {_compact_text(long_ascii, 20)}")
    _line(f"_clip_to_width(30x, width=20) -> {_clip_to_width(long_ascii, 20)}")
    _line(f"_clip_to_width(cjk, width=12) -> {_clip_to_width(long_cjk, 12)}")
