"""Slash-command catalog and argument parsing shared by every interactive frontend.

Command names are identifiers the user types, not catalog text. This module
is the single list of them: the REPL resolves input through it, and terminal
completion and help derive their rows from it. Help descriptions stay in the
frontend's message catalog under ``screens.help.<help_key>``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class SlashCommand:
    command_id: str
    # Typed spellings, canonical first; completion lists them in this order.
    words: tuple[str, ...]
    # Help-row syntax and catalog key; empty for commands without a help row.
    syntax: str = ""
    help_key: str = ""
    # Position of the help row; completion follows table order instead.
    help_rank: int = 0


# Table order is the completion order.
COMMANDS: tuple[SlashCommand, ...] = (
    SlashCommand("help", ("/help",)),
    SlashCommand("exit", ("/exit", "/quit"), "/exit, /quit", "exit", 0),
    SlashCommand("messages", ("/messages",), "/messages", "messages", 1),
    SlashCommand("model", ("/model",), "/model", "model", 2),
    SlashCommand("effort", ("/effort",), "/effort [option]", "effort", 3),
    SlashCommand("attach", ("/attach",), "/attach <path>", "attach", 4),
    SlashCommand("clear", ("/clear",), "/clear", "clear", 5),
    SlashCommand("stats", ("/stats",), "/stats", "stats", 6),
    SlashCommand("compact", ("/compact",), "/compact", "compact", 7),
    SlashCommand("summary", ("/summary",), "/summary", "summary", 8),
    SlashCommand("approval", ("/approval",), "/approval", "approval", 20),
    SlashCommand("plan", ("@planner", "/plan"), "@planner <task>, /plan <task>", "plan", 9),
    SlashCommand("steer", ("/steer",), "/steer <text>", "steer", 10),
    SlashCommand("tools", ("/tools",), "/tools", "tools", 11),
    SlashCommand("skill", ("/skill",), "/skill [list | reload | <name> [task]]", "skill", 12),
    SlashCommand("save", ("/save",), "/save", "save", 13),
    SlashCommand("runs", ("/runs",), "/runs", "runs", 14),
    SlashCommand("checkpoints", ("/checkpoints",), "/checkpoints", "checkpoints", 15),
    SlashCommand("rollback", ("/rollback",), "/rollback [id|--last-turn]", "rollback", 16),
    SlashCommand("resume", ("/resume",), "/resume [id|latest]", "resume", 17),
    SlashCommand("delete_run", ("/delete-run",), "/delete-run <id>", "delete_run", 18),
    SlashCommand("prune_runs", ("/prune-runs",), "/prune-runs --done", "prune_runs", 19),
)

# Bare words that also exit, so a user who forgets the slash is not stuck.
_BARE_EXIT_WORDS = ("exit", "quit")
_BY_WORD = {word: command for command in COMMANDS for word in command.words}


def is_command_input(text: str) -> bool:
    """Whether submitted (stripped, non-empty) text is a command rather than a message."""
    parts = text.lower().split()
    first = parts[0]
    return text.startswith("/") or first == "@planner" or (first in _BARE_EXIT_WORDS and len(parts) == 1)


def resolve_command(word: str) -> SlashCommand | None:
    """Command for a typed first word (case-insensitive), or None if unknown."""
    word = word.lower()
    if word in _BARE_EXIT_WORDS:
        return _BY_WORD["/exit"]
    return _BY_WORD.get(word)


def completion_words() -> list[str]:
    return [word for command in COMMANDS for word in command.words]


def help_rows() -> tuple[tuple[str, str], ...]:
    """(syntax, help_key) rows in help order."""
    rows = sorted((command for command in COMMANDS if command.help_key), key=lambda command: command.help_rank)
    return tuple((command.syntax, command.help_key) for command in rows)


ROLLBACK_USAGE = (
    "usage: /rollback [checkpoint_id|--last-turn] [--force] | /rollback --retry [--force] | /rollback --abandon"
)


@dataclass(frozen=True)
class RollbackArgs:
    """Parsed /rollback arguments; `target` is None to pick interactively."""

    action: Literal["rollback", "retry", "abandon"]
    force: bool = False
    target: str | None = None
    last_turn: bool = False


def parse_rollback_args(parts: list[str]) -> RollbackArgs | None:
    """Parse `/rollback ...` words; None means the usage is wrong."""
    retry = "--retry" in parts
    abandon = "--abandon" in parts
    if retry or abandon:
        if (
            (retry and abandon)
            or (abandon and parts[1:] != ["--abandon"])
            or (retry and any(part not in {"--retry", "--force"} for part in parts[1:]))
        ):
            return None
        return RollbackArgs("retry" if retry else "abandon", force="--force" in parts)
    args = [part for part in parts[1:] if part != "--force"]
    if len(args) > 1:
        return None
    force = "--force" in parts
    if args and args[0] == "--last-turn":
        return RollbackArgs("rollback", force=force, last_turn=True)
    return RollbackArgs("rollback", force=force, target=args[0] if args else None)
