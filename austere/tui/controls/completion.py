"""Slash 命令补全。

命令名是**标识符**不是文案（用户要照着敲），所以它们不进文案目录。
"""

from __future__ import annotations

from prompt_toolkit.completion import Completer, WordCompleter

_V2_COMMANDS = [
    "/help",
    "/exit",
    "/quit",
    "/messages",
    "/model",
    "/effort",
    "/attach",
    "/clear",
    "/stats",
    "/compact",
    "/summary",
    "/approval",
    "@planner",
    "/plan",
    "/steer",
    "/tools",
    "/skill",
    "/save",
    "/runs",
    "/checkpoints",
    "/rollback",
    "/resume",
    "/delete-run",
    "/prune-runs",
]


class V2CommandCompleter(Completer):
    def get_completions(self, document, complete_event):
        # Async completion may start after submit has already reset the buffer.
        # Only an explicit completion request should open a menu on empty input.
        if not document.text and complete_event.text_inserted:
            return
        completer = WordCompleter(_V2_COMMANDS, ignore_case=True, sentence=True)
        yield from completer.get_completions(document, complete_event)
