from __future__ import annotations

from rich.console import Group
from rich.padding import Padding
from rich.syntax import Syntax


def _render_to_text(recording_console, renderable) -> str:
    if renderable is None:
        return ""
    recording_console.print(renderable)
    return recording_console.export_text(clear=True)


def _syntax_blocks(renderable) -> list[Syntax]:
    blocks: list[Syntax] = []
    if isinstance(renderable, Syntax):
        return [renderable]
    if isinstance(renderable, Group):
        for child in renderable.renderables:
            blocks.extend(_syntax_blocks(child))
    elif isinstance(renderable, Padding):
        blocks.extend(_syntax_blocks(renderable.renderable))
    return blocks
