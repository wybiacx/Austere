"""Width-aware live tool bodies, with time frozen at publication."""

from __future__ import annotations

from dataclasses import dataclass

from rich.console import Group
from rich.constrain import Constrain
from rich.padding import Padding
from rich.text import Text

from austere.tui.blocks.clamp import COMMAND_MAX_WIDTH, ClampedCommand, ClampedOutput
from austere.tui.blocks.result import block, branch_row
from austere.tui.layout.animation import shimmer_fragments


@dataclass(frozen=True)
class ToolActivity:
    heading: str
    elapsed: float
    command: str = ""
    command_lines: int | None = 2
    lines: tuple[str, ...] = ()
    shimmer: bool = False
    separate_lines: bool = False
    output_max_lines: int | None = 6
    styled_lines: tuple[Text, ...] | None = None
    lines_style: str = "body"
    output_max_width: int | None = None

    def __rich_console__(self, console, options):
        head = Text(self.heading, style="tool_text")
        if self.shimmer:
            head = Text.assemble(
                *((text, style.removeprefix("fg:")) for style, text in shimmer_fragments(self.heading, self.elapsed))
            )
        if self.command:
            # Expanded (Ctrl+O) shows the whole command at the folded form's
            # width cap (D54): more lines, same right edge.
            command = (
                Constrain(Text(self.command, style="body"), COMMAND_MAX_WIDTH)
                if self.command_lines is None
                else ClampedCommand(self.command, max_lines=self.command_lines)
            )
            head = Group(head, Padding(command, (0, 0, 0, 2)))
        if self.separate_lines:
            yield head
            lines = self.lines if self.output_max_lines is None else self.lines[-self.output_max_lines :]
            for line in lines:
                body = (
                    Text(line, style=self.lines_style)
                    if self.output_max_lines is None
                    else ClampedOutput((line,), max_lines=1, style=self.lines_style, bounded=True)
                )
                if self.output_max_width is not None:
                    body = Constrain(body, self.output_max_width)
                yield branch_row(body)
            return
        body = None
        if self.lines:
            lines = self.styled_lines if self.styled_lines is not None else self.lines
            body = (
                Text("\n", style=self.lines_style).join(lines)
                if self.output_max_lines is None
                else ClampedOutput(
                    lines, max_lines=self.output_max_lines, style=self.lines_style, tail=True, bounded=True
                )
            )
            if self.output_max_width is not None:
                body = Constrain(body, self.output_max_width)
        yield block(head, body)
