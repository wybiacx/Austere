"""启动横幅与 /help 命令表。"""

from __future__ import annotations

from rich.console import Group
from rich.text import Text

from austere.tui.console import get_console, without_output_margin
from austere.tui.layout import key_value_lines, left_ruled, section_rule
from austere.tui.theme import GLYPHS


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
    meta.append(f" {GLYPHS['label_sep']} ", style="muted")
    meta.append(reasoning, style="banner.meta")
    if mcp:
        meta.append(f" {GLYPHS['label_sep']} ", style="muted")
        meta.append("mcp", style="muted")

    hint = Text(
        f"/help for commands {GLYPHS['label_sep']} /exit to quit "
        f"{GLYPHS['label_sep']} shift+tab approval {GLYPHS['label_sep']} ctrl+l clears input "
        f"{GLYPHS['label_sep']} ctrl+j newline {GLYPHS['label_sep']} esc/ctrl+c stop {GLYPHS['label_sep']} esc retract",
        style="muted",
    )

    with without_output_margin(console):
        console.print()
        console.print(left_ruled(Group(title, meta), rule_style="left_rule.accent"))
        console.print()
        console.print(hint)
        console.print()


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
    console.print()
    console.print(section_rule("commands"))
    console.print(key_value_lines(rows, key_style="accent", val_style="muted"))
    console.print(section_rule())
    console.print()
