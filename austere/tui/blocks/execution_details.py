"""Unclamped execution detail sources; file access belongs to the session port."""

from __future__ import annotations

from dataclasses import dataclass

from rich.console import Group, RenderableType
from rich.padding import Padding
from rich.text import Text

from austere.app.output_details import ToolOutputReference
from austere.tui import messages
from austere.tui.blocks.result import branch_row


@dataclass(frozen=True)
class ExecutionDetails:
    head: RenderableType
    command: str
    text: str
    reference: ToolOutputReference | None = None
    chunks: tuple[str, ...] = ()
    ready: bool = False
    error: str = ""
    reference_exit_code: bool = False
    # Persisted background logs omit the status header already present in inline/fallback text.
    reference_prefix: str = ""

    def parts(self) -> tuple[RenderableType, ...]:
        header = (
            Group(self.head, Padding(Text(self.command, style="body"), (0, 0, 0, 2))) if self.command else self.head
        )
        if not self.ready:
            return header, branch_row(Text(messages.text("transcript.details.loading"), style="muted"))
        result: list[RenderableType] = [header]
        for index, chunk in enumerate(self.chunks):
            text = Text(chunk.removesuffix("\n"), style="body")
            result.append(branch_row(text) if index == 0 else Padding(text, (0, 0, 0, 4)))
        if self.error:
            result.append(
                branch_row(Text(messages.text("transcript.details.unavailable", reason=self.error), style="warning"))
            )
        return tuple(result)

    def __rich_console__(self, console, options):
        yield from self.parts()
