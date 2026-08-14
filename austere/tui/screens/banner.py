"""启动横幅与 /help 命令表。"""

from __future__ import annotations

from rich.console import Group
from rich.text import Text

from austere.tui import messages
from austere.tui.console import get_console
from austere.tui.display import get_display
from austere.tui.layout import LABEL_SEP, key_value_lines, left_ruled, section_rule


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
        LABEL_SEP.join(
            messages.text(f"screens.banner.hint.{name}")
            for name in ("help", "exit", "approval", "clear_input", "newline", "stop", "retract")
        ),
        style="muted",
    )

    get_display().begin_screen()
    console.print(left_ruled(Group(title, meta), rule_style="left_rule.accent"), margin=False)
    console.print()
    console.print(hint, margin=False)
    get_display().end_screen()


def print_help() -> None:
    console = get_console()
    # 左列是命令与键位的写法（标识符，不进目录），右列是说明（目录键）。
    rows = [
        (syntax, messages.text(f"screens.help.{key}"))
        for syntax, key in (
            ("/exit, /quit", "exit"),
            ("/messages", "messages"),
            ("/attach <path>", "attach"),
            ("Alt+V / Ctrl+V", "paste"),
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
            ("/rollback [id|--last-turn], Esc Esc", "rollback"),
            ("/resume [id|latest]", "resume"),
            ("/delete-run <id>", "delete_run"),
            ("/prune-runs --done", "prune_runs"),
            ("/approval", "approval"),
        )
    ]
    get_display().begin_screen()
    console.print(section_rule(messages.text("screens.title.help")))
    console.print(key_value_lines(rows, key_style="accent", val_style="muted"))
    console.print(section_rule())
    get_display().end_screen()
