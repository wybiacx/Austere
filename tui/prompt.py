"""Prompt input helpers."""

import asyncio
import sys

from prompt_toolkit import PromptSession
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.history import InMemoryHistory

from tui.style import COMMAND_COMPLETER, UI_STYLE, bottom_toolbar

_prompt_session: PromptSession | None = None


def make_prompt_session() -> PromptSession:
    return PromptSession(
        completer=COMMAND_COMPLETER,
        history=InMemoryHistory(),
        auto_suggest=AutoSuggestFromHistory(),
        complete_while_typing=True,
        style=UI_STYLE,
        bottom_toolbar=bottom_toolbar,
    )


async def read_prompt(prompt_text: str) -> str:
    """Read one interactive line with better wide-character editing support."""
    global _prompt_session
    if sys.stdin.isatty():
        if _prompt_session is None:
            _prompt_session = make_prompt_session()
        return await _prompt_session.prompt_async([("class:prompt", prompt_text)])
    return await asyncio.to_thread(input, prompt_text)

