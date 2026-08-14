"""启动横幅与 /help 命令表。"""

from __future__ import annotations

from rich.console import Group
from rich.text import Text

from austere.tui import messages
from austere.tui.console import get_console
from austere.tui.display import get_display
from austere.tui.keys import key_syntax
from austere.tui.layout import LABEL_SEP, key_value_lines, left_ruled, section_rule

# 常驻提示是**精选**，/help 的键位节才是全表（D23）。选进来的判据是「不说就
# 发现不了、且每次会话都可能用到」：模式切换、编辑三键、Esc 家族三义。面板
# 导航（↓ 聚焦 chip、hjkl、1-9、x kill）留给 /help 与面板自己的图例——它们
# 只在有后台任务时才有意义，横幅在会话开头就打完了。
_BANNER_HINT_KEYS = (
    "help",
    "exit",
    "approval",
    "clear_input",
    "newline",
    "paste",
    "stop",
    "retract",
    "rollback",
)

# /help 命令节：左列是命令写法（标识符，不进目录），右列取目录说明。
_COMMAND_ROWS = (
    ("/exit, /quit", "exit"),
    ("/messages", "messages"),
    ("/attach <path>", "attach"),
    ("/clear", "clear"),
    ("/stats", "stats"),
    ("/compact", "compact"),
    ("/summary", "summary"),
    ("@planner <task>, /plan <task>", "plan"),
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
    (("ctrl_j",), "newline"),
    (("ctrl_l",), "clear_input"),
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
    # 共享导航约定（I1）的两条。它们没有别的可发现处：三个控件自己的图例都在
    # 跟宽度抢列，只列最短路径。
    (("vim",), "vim"),
    (("digits",), "digits"),
)


def print_banner(
    provider: str,
    model: str,
    *,
    mcp: bool = False,
    reasoning: str = "default",
) -> None:
    console = get_console()

    title = Text("austere", style="banner.title")

    meta = Text()
    meta.append(model, style="banner.meta")
    meta.append(LABEL_SEP, style="muted")
    meta.append(reasoning, style="banner.meta")
    if mcp:
        meta.append(LABEL_SEP, style="muted")
        meta.append("mcp", style="muted")

    hint = Text(
        LABEL_SEP.join(messages.hint(f"screens.banner.hint.{name}") for name in _BANNER_HINT_KEYS),
        style="muted",
    )

    get_display().begin_screen()
    console.print(left_ruled(Group(title, meta), rule_style="left_rule.accent"), margin=False)
    console.print()
    console.print(hint, margin=False)
    get_display().end_screen()


def print_help() -> None:
    """命令节 + 键位节两节一屏。

    两节而不是一张混合表：命令与键位是两类东西（一类打进输入框、一类按下去
    就生效），混在一列里读者要先分辨每行属于哪类。分节也让键位节能列全——
    横幅只放得下精选，`↓` 聚焦 chip、面板三键从前无处可说（I4）。
    """
    console = get_console()
    # 两节的左列都是**写法**（命令与键位都是标识符，不进目录），右列是说明。
    commands = [(syntax, messages.text(f"screens.help.{name}")) for syntax, name in _COMMAND_ROWS]
    key_rows = [(key_syntax(*names), messages.hint(f"screens.help.key.{name}")) for names, name in _KEY_ROWS]
    get_display().begin_screen()
    console.print(section_rule(messages.text("screens.title.help")))
    console.print(key_value_lines(commands, key_style="accent", val_style="muted"))
    console.print(section_rule(messages.text("screens.title.keys")))
    console.print(key_value_lines(key_rows, key_style="accent", val_style="muted"))
    console.print(section_rule())
    get_display().end_screen()
