"""sheets 族 — 原语对照表：把格式化原语的全分支矩阵直接打进快照。

这些「表」让格式化原语的差异一眼可读：矩阵逐行列出输入 → 输出，改动后 diff
直接显示哪个分支的输出变了。矩阵由源表
（`_READ_ONLY_TALLY`、`messages.en.PLURALS` 等）迭代生成，源表加词条时快照自动
扩行。
"""

from __future__ import annotations

import os

from rich.text import Text

from austere.tui.console import get_console
from austere.tui.layout import (
    compact,
    count_phrase,
    display_tool_name,
    format_duration,
    format_turn_duration,
    omitted_earlier_note,
    omitted_more_note,
    read_only_tally_noun_key,
    read_only_tally_verb,
    truncate,
)
from austere.tui.layout.counting import _READ_ONLY_TALLY
from austere.tui.live.head import _tool_count_segments
from austere.tui.messages import en
from austere.tui.screens.notices import _wake_status_text
from austere.tui.stream.paths import _shorten_display_path
from austere.tui.stream.turn import _background_clause
from tests.helpers.tui_snapshot.registry import scenario


def _line(text: str) -> None:
    get_console().print(Text(text, style="body"))


@scenario("counting-tense-matrix", "sheets", covers=("sheet:counting",))
def _counting_tense_matrix():
    labels = [*_READ_ONLY_TALLY, "GitLog", "GitDiff", "SomeMcpTool"]
    for label in labels:
        for past in (False, True):
            for count in (1, 3):
                verb = read_only_tally_verb(label, past=past)
                phrase = f"{verb} {count_phrase(count, read_only_tally_noun_key(label))}"
                _line(f"{label:<12} past={int(past)} n={count} -> {phrase}")


@scenario("plural-forms-matrix", "sheets", covers=("sheet:counting",))
def _plural_forms_matrix():
    # 词形表的全条目 × 计数分支：它是「全站只有一种计数写法」这条的证据面，
    # 往后加名词时自动扩行。
    #
    # 英语只有 one/other 两栏，0/1/2 就穷尽了分支；接入带 few/many 的语言时这里
    # 要按该 locale 的临界值补计数，否则新栏进不了快照。行宽也是有意控制的——
    # 一行一个词条不换行，diff 才逐词条可读。
    for key in sorted(en.PLURALS):
        row = " | ".join(count_phrase(count, key) for count in (0, 1, 2))
        _line(f"{key:<16} -> {row}")
    _line(f"grouped          -> {count_phrase(15234, 'token', grouped=True)}")
    _line(f"no noun          -> {count_phrase(3)}")
    _line(f"unknown key      -> {count_phrase(2, 'widget')}")


@scenario("background-clause", "sheets", covers=("sheet:counting",))
def _background_clause_sheet():
    for explorations, commands in ((0, 0), (1, 0), (0, 1), (2, 1), (3, 2)):
        clause = _background_clause(explorations, commands) or "(empty)"
        _line(f"explorations={explorations} commands={commands} -> {clause}")


@scenario("chip-and-tool-counts", "sheets", covers=("sheet:counting",))
def _chip_and_tool_counts():
    # 状态栏 chip 的单复数分支。走 `count_phrase` 与 `adapter._bottom_toolbar`
    # 同一条路径（9B 之前它在 adapter 里是内联的 `if count == 1`，本表当时手抄
    # 了一份对照）——手抄的对照不会跟着生产路径变，读起来却像在跟踪它。
    for count, key in ((1, "shell"), (2, "shell"), (1, "subagent"), (3, "subagent")):
        _line(f"chip  n={count} {key:<9} -> {count_phrase(count, key)}")
    # live 区的 `N tools` 段：0 不出段，1 与 2 各占一栏。
    for count in (0, 1, 2):
        _line(f"tool-count n={count} -> {_tool_count_segments(count) or ['(empty)']}")


@scenario("omitted-note-counts", "sheets", covers=("sheet:counting",))
def _omitted_note_counts():
    # 两族省略脚注在 0/1/2/5 上的全分支。只喂默认名词——其余名词（diff line /
    # match / result）由渲染级场景覆盖，这样本表的源码不随格式化器签名变化，
    # 表里出现的差异一定是行为差异。
    for count in (0, 1, 2, 5):
        _line(f"more   n={count} -> {omitted_more_note(count)}")
        _line(f"earlier n={count} -> {omitted_earlier_note(count)}")


@scenario("duration-formats", "sheets", covers=("sheet:duration",))
def _duration_formats():
    # D16 整秒制单一策略：0 / 亚秒 ms / 整秒 / 分钟四段一条曲线。
    for ms in (0, 450, 999, 1000, 1234, 9999, 12345, 59000, 60000, 87000, 3661000):
        _line(f"format_duration({ms}) -> {format_duration(ms)}")
    # 同一策略的两种喂入粒度：turn 级表面先取整秒，工具脚注给原始毫秒。
    _line(f"turn marker  87450ms -> {format_turn_duration(87.45)}")
    _line(f"tool footer  1234ms  -> {format_duration(1234)}")
    _line(f"stats        12345ms -> {format_duration(12345)}")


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
    home = os.path.expanduser("~")
    for label, path in cases:
        # Outside the workspace a path stays absolute, home included (no `~`,
        # D53); the temp home prefix is masked so the sheet stays machine-free.
        _line(f"{label:<10} -> {_shorten_display_path(path).replace(home, '<HOME>', 1)}")


@scenario("wake-status-text", "sheets")
def _wake_status_text_sheet():
    for exit_code in (0, 2, -15):
        _line(f"exit_code={exit_code:>3} -> {_wake_status_text(exit_code)}")


@scenario("ellipsis-and-clip", "sheets", covers=("sheet:truncation",))
def _ellipsis_and_clip():
    long_ascii = "x" * 30
    long_cjk = "宽字符文本" * 6
    # D15 收敛后的单一实现：cell 计数 + token 化 …；
    # truncate 只截断，compact 先折叠空白再截断。
    _line(f"truncate(30x, width=20)  -> {truncate(long_ascii, 20)}")
    _line(f"truncate(cjk, width=12)  -> {truncate(long_cjk, 12)}")
    _line(f"compact(ws+30x, 20)      -> {compact('a  b\nc ' + long_ascii, 20)}")
