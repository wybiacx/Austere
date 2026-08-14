"""启动横幅与 /help 命令表。"""

from __future__ import annotations

from rich.console import Group
from rich.text import Text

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
            (
                "/help for commands",
                "/exit to quit",
                "shift+tab approval",
                "ctrl+l clears input",
                "ctrl+j newline",
                "esc/ctrl+c stop",
                "esc retract",
            )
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
    rows = [
        ("/exit, /quit", "exit the repl"),
        ("/messages", "print history items"),
        ("/attach <path>", "attach an image to the next prompt"),
        ("Alt+V / Ctrl+V", "paste the system clipboard (use Alt+V in Windows Terminal)"),
        ("/clear", "clear conversation"),
        ("/stats", "run / step / token stats"),
        ("/compact", "compact context in tiers ('/compact force' always summarizes)"),
        ("/summary", "print latest summary"),
        ("@planner <task>, /plan <task>", "enter plan mode (persists across turns); bare /plan exits"),
        ("/tools", "list available tools"),
        ("/skill [list | reload | <name> [task]]", "list / reload skills, or load one"),
        ("/save", "save current run snapshot"),
        ("/runs", "list saved run snapshots"),
        ("/checkpoints", "list conversation rollback points"),
        ("/rollback [id|--last-turn], Esc Esc", "choose a rollback point and scope"),
        ("/resume [id|latest]", "load a run; continue if executable"),
        ("/delete-run <id>", "delete a saved run snapshot"),
        ("/prune-runs --done", "delete completed run snapshots"),
        ("/approval", "cycle approval mode: manual / auto edits / auto (shift+tab)"),
    ]
    get_display().begin_screen()
    console.print(section_rule("commands"))
    console.print(key_value_lines(rows, key_style="accent", val_style="muted"))
    console.print(section_rule())
    get_display().end_screen()
