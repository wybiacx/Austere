"""Unclamped tool detail sources; file access belongs to the session port."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from rich.console import Group, RenderableType
from rich.constrain import Constrain
from rich.padding import Padding
from rich.syntax import Syntax
from rich.text import Text

from austere.app.output_details import ToolOutputReference
from austere.tui import messages
from austere.tui.blocks.clamp import COMMAND_MAX_WIDTH
from austere.tui.blocks.diff import render_review_diff
from austere.tui.blocks.result import branch_row
from austere.tui.layout.ansi import OutputDecoder
from austere.tui.markdown import CompactMarkdown
from austere.tui.theme import syntax_theme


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
    body_format: Literal["text", "code", "diff", "markdown"] = "text"
    language: str = "text"
    truncated: bool = False
    ansi_output: bool = False
    output_max_width: int | None = None

    def parts(self, *, check: Callable[[], None] | None = None) -> tuple[RenderableType, ...]:
        # The full command wraps at the same cap as its folded two-line form
        # (D54), so toggling Ctrl+O only adds lines, never moves the right edge.
        command = Constrain(Text(self.command, style="body"), COMMAND_MAX_WIDTH)
        header = Group(self.head, Padding(command, (0, 0, 0, 2))) if self.command else self.head
        if not self.ready:
            return header, branch_row(Text(messages.text("transcript.details.loading"), style="muted"))
        result: list[RenderableType] = [header]
        if self.body_format == "text":
            decoder = OutputDecoder(check=check) if self.ansi_output else None
            for index, chunk in enumerate(self.chunks):
                if check is not None:
                    check()
                value = chunk.removesuffix("\n")
                text = decoder.feed(value) if decoder is not None else Text(value)
                text.style = "body"
                body = Constrain(text, self.output_max_width) if self.output_max_width is not None else text
                result.append(
                    branch_row(body)
                    if index == 0
                    else Padding(body, (0, 0, 0, 4), expand=self.output_max_width is None)
                )
        elif self.chunks:
            text = "".join(self.chunks)
            if self.body_format == "markdown":
                body = CompactMarkdown(text)
            elif self.body_format == "diff":
                body = render_review_diff(text, lang=self.language)
            else:
                body = Syntax(
                    text,
                    self.language,
                    theme=syntax_theme(),
                    background_color="default",
                    line_numbers=True,
                    word_wrap=True,
                )
            if self.output_max_width is not None:
                body = Constrain(body, self.output_max_width)
            result.append(branch_row(body))
        if self.truncated:
            result.append(branch_row(Text(messages.text("transcript.details.truncated"), style="warning")))
        if self.error:
            result.append(
                branch_row(Text(messages.text("transcript.details.unavailable", reason=self.error), style="warning"))
            )
        return tuple(result)

    def __rich_console__(self, console, options):
        yield from self.parts()
