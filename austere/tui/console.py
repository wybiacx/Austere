"""Single Rich Console instance for v2 TUI.

集中点：所有 v2 渲染走这个 console，主题已绑定。需要 mock 时直接替换 `_console`。
"""

from __future__ import annotations

import sys

from rich.console import Console

from austere.tui.theme import ATELIER_THEME

_console: Console | None = None


def get_console() -> Console:
    global _console
    if _console is None:
        _console = Console(
            theme=ATELIER_THEME,
            force_terminal=None,
            soft_wrap=False,
            file=sys.stdout,
            highlight=False,
        )
    return _console


def set_console(console: Console) -> None:
    """Test hook：替换底层 console（用于捕获输出）。"""
    global _console
    _console = console


def reset_console() -> None:
    global _console
    _console = None
