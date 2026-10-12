"""启动横幅与 /help 命令表。"""

from __future__ import annotations

from collections.abc import Sequence

from rich.console import Group
from rich.text import Text

from austere.tui import messages
from austere.tui.console import get_console
from austere.tui.display import get_display
from austere.tui.keys import key_syntax
from austere.tui.layout import (
    LABEL_SEP,
    key_value_lines,
    left_ruled,
    pack_label_rows,
    rotate_word,
    section_rule,
)

# 常驻提示是**精选**，/help 的键位节才是全表（D23）。落到屏上是「固定两条 +
# 轮换一条」（D34）：一次只说三件事，横幅回到一行。
#
# 固定的是每次会话都真的会用到的两条——求助与退出。剩下的按「不说就发现不了」
# 留在轮换池里，每次启动露一条：一堵墙会被整体略过，一条会被读完，几次会话下来
# 池子就走遍了。轮换走 `rotate_word`（与流式状态词同一个原语），所以快照 harness
# 对 `layout.text.random` 的桩同样把它钉死。
_BANNER_FIXED_HINTS = ("help", "exit")

# Esc 家族三条（stop / retract / rollback）**不进横幅**：`stop` 由 spinner 的
# `live.exec.stop_hint` 在真正用得上的那一刻原样说一遍，横幅里是纯重复；另两条
# 随它一起退到 `/help` 的键位节，那里本就是全表。面板导航（↓ 聚焦 chip、hjkl、
# 1-9、x kill）同理留给 /help 与面板自己的图例——它们只在有后台任务时才有意义，
# 横幅在会话开头就打完了。
_BANNER_TIP_HINTS = ("newline", "clear_input", "paste", "approval")

# /help 命令节：左列是命令写法（标识符，不进目录），右列取目录说明。
_COMMAND_ROWS = (
    ("/exit, /quit", "exit"),
    ("/messages", "messages"),
    ("/model", "model"),
    ("/effort [option]", "effort"),
    ("/attach <path>", "attach"),
    ("/clear", "clear"),
    ("/stats", "stats"),
    ("/compact", "compact"),
    ("/summary", "summary"),
    ("@planner <task>, /plan <task>", "plan"),
    ("/steer <text>", "steer"),
    ("/tools", "tools"),
    ("/skill [list | reload | <name> [task]]", "skill"),
    ("/save", "save"),
    ("/runs", "runs"),
    ("/checkpoints", "checkpoints"),
    ("/rollback [id|--last-turn]", "rollback"),
    ("/resume [id|latest]", "resume"),
    ("/delete-run <id>", "delete_run"),
    ("/prune-runs --done", "prune_runs"),
    ("/approval", "approval"),
)

# /help 键位节（D23）：左列由 `keys.key_syntax` 拼，所以写法与实际绑定同源；
# 一条覆盖一个绑定，包括横幅上说不下的那几个（↓ 聚焦 chip、面板三键）。
_KEY_ROWS = (
    (("enter",), "send"),
    (("shift_enter", "ctrl_j"), "newline"),
    (("ctrl_l",), "clear_input"),
    (("ctrl_o",), "tool_details"),
    (("page_up", "page_down"), "chat_scroll"),
    (("ctrl_home", "ctrl_end"), "chat_edges"),
    (("alt_v", "ctrl_v"), "paste"),
    (("shift_tab",), "approval"),
    (("esc",), "stop"),
    (("esc_esc",), "rollback"),
    (("ctrl_c",), "interrupt"),
    (("ctrl_d",), "eof"),
    (("down",), "chips"),
    (("up_down",), "panel_select"),
    (("left_right",), "panel_switch"),
    (("kill",), "panel_kill"),
    # 共享导航约定的两条。它们没有别的可发现处：三个控件自己的图例都在
    # 跟宽度抢列，只列最短路径。
    (("vim",), "vim"),
    (("digits",), "digits"),
)


def _hint_row(items: Sequence[str]) -> Text:
    """一行提示：条目取 `muted`，分隔符退到 `subtle`。

    分隔符与竖条、分节线同属结构字形，`subtle` 正是那一档；整行同色时那些 `·`
    与提示本身抢一样的注意力，恰恰是「一堵墙」观感的一半。
    """
    row = Text()
    for index, item in enumerate(items):
        if index:
            row.append(LABEL_SEP, style="subtle")
        row.append(item, style="muted")
    return row


def print_banner(
    model: str,
    *,
    mcp: bool = False,
    reasoning: str = "default",
) -> None:
    console = get_console()

    title = Text("austere", style="banner.title")

    meta = Text()
    meta.append(model, style="banner.meta")
    meta.append(LABEL_SEP, style="subtle")
    meta.append(reasoning, style="banner.meta")
    if mcp:
        meta.append(LABEL_SEP, style="subtle")
        meta.append("mcp", style="muted")

    # 提示行与竖条块一样顶格（`margin=False`），不走 transcript 的 2 列边距：
    # 缩进会让它读成竖条块漏掉了自己那根竖条。装箱宽度因此是整幅——三条通常
    # 一行放得下，窄终端上才续行。
    names = (*_BANNER_FIXED_HINTS, rotate_word(_BANNER_TIP_HINTS))
    hints = pack_label_rows(
        [messages.hint(f"screens.banner.hint.{name}") for name in names],
        console.width,
    )

    display = get_display()
    if not display.owes_transcript_gap():
        # 横幅通常是会话的第一次打印，上面紧挨着的是用户的 shell 提示行；这时
        # 没有欠账可还，`begin_screen` 什么都不打，横幅就直接贴了上去。前面有
        # 通知行时相反——欠账已经记下，空行由 `begin_screen` 还，不能再打一个。
        # 用 `print()` 而非 `line(1)`：后者的 `NewLine` 会被 margin 包一层，打出
        # 来的是两个空格而不是空行。
        console.print()
    display.begin_screen()
    console.print(left_ruled(Group(title, meta), rule_style="left_rule.accent"), margin=False)
    console.print()
    for row in hints:
        console.print(_hint_row(row), margin=False)
    display.end_screen()


def print_help() -> None:
    """命令节 + 键位节两节一屏。

    两节而不是一张混合表：命令与键位是两类东西（一类打进输入框、一类按下去
    就生效），混在一列里读者要先分辨每行属于哪类。分节也让键位节能列全——
    横幅只放得下精选，`↓` 聚焦 chip、面板三键从前无处可说。
    """
    console = get_console()
    # 两节的左列都是**写法**（命令与键位都是标识符，不进目录），右列是说明。
    commands = [(syntax, messages.text(f"screens.help.{name}")) for syntax, name in _COMMAND_ROWS]
    key_rows = [(key_syntax(*names), messages.hint(f"screens.help.key.{name}")) for names, name in _KEY_ROWS]
    get_display().begin_screen()
    console.print(section_rule(messages.text("screens.title.help")))
    console.print(key_value_lines(commands, key_style="body", val_style="muted"))
    console.print(section_rule(messages.text("screens.title.keys")))
    console.print(key_value_lines(key_rows, key_style="body", val_style="muted"))
    console.print(section_rule())
    get_display().end_screen()
