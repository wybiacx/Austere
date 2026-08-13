"""行数钳制的可渲染体：命令行、命令输出、markdown 正文各一份。

三者互不引用；预算单位与折叠方向的取舍见各自 docstring。
"""

from __future__ import annotations

from rich.console import Console, ConsoleOptions, RenderResult
from rich.segment import Segment
from rich.text import Text

from austere.tui.layout import ELLIPSIS
from austere.tui.markdown import CompactMarkdown


class _ClampedCommand:
    """Plain-text command body wrapped and clamped to at most `max_lines`
    visual lines; an over-long command is cropped with a trailing …. The live
    toolbar renders the running command through this same primitive at the same
    width (`adapter._clamped_command_lines`), so the live→committed handoff
    never reflows.

    Embedded newlines and whitespace runs collapse to single spaces *before*
    wrapping, so a multi-line command flows as one logical line and the two-line
    clamp never silently drops a trailing line (e.g. a script's closing `done`).
    The full multi-line form stays visible in the approval panel and the tool
    journal; this transcript body is a compact summary."""

    def __init__(self, command: str, *, max_lines: int = 2) -> None:
        self.command = " ".join(command.split())
        self.max_lines = max_lines

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        lines = console.render_lines(Text(self.command), options, pad=False)
        if len(lines) <= self.max_lines:
            for line in lines:
                yield from line
                yield Segment.line()
            return
        for line in lines[: self.max_lines - 1]:
            yield from line
            yield Segment.line()
        # Crop the last kept line to leave a cell for the … truncation marker.
        last = Segment.adjust_line_length(lines[self.max_lines - 1], max(1, options.max_width - 1), pad=False)
        yield from last
        # Plain … (no style lookup): the command line is default-colored, and a
        # bare Console without the theme can't resolve a named style.
        yield Segment(ELLIPSIS)
        yield Segment.line()


class _ClampedOutput:
    """Command output clamped to `max_lines`, counted after wrapping so a
    single 1000-char line can't blow the block open.

    Direction follows what the output is worth reading for. A successful
    command leads with its subject (`ls`, `git log`, `cat`), so the default
    keeps the HEAD and folds the rest into a footer below. A FAILING command
    is read for its diagnosis, and the execution tools put that at the end —
    `_format_output` appends stderr after stdout, so a traceback is structurally
    the last thing in the text. `tail=True` keeps those last lines instead and
    moves the notice above them, so a red block always carries its reason.

    Either way the omitted remainder stays in the tool journal and in the
    model's context, which always receive the full text.

    Lines are rendered one at a time and the walk stops at the budget, so a
    10k-line output never renders 10k lines to show 4. A line the budget cuts
    mid-way is cropped with a … (same idiom as `_ClampedCommand`) and counts as
    shown, so the notice only tallies lines with nothing on screen.
    """

    def __init__(self, text: str, *, max_lines: int, style: str = "body", tail: bool = False) -> None:
        self.lines = (text or "").splitlines()
        self.max_lines = max_lines
        self.style = style
        self.tail = tail

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        # The marker carries the body's own style: in a failed command's block
        # the text is `danger`, and a default-colored … would read as unrelated.
        # `default` keeps a themeless Console (an embedder's, a bare test one)
        # from raising MissingStyle — the same fallback `Text.render` uses.
        ellipsis = Segment(ELLIPSIS, console.get_style(self.style, default=""))
        crop_width = max(1, options.max_width - 1)

        shown: list[list[Segment]] = []
        consumed = 0
        # Walking from the tail is the same budget loop in reverse: step back
        # through the lines and prepend, so the kept window grows upward.
        for line in reversed(self.lines) if self.tail else self.lines:
            remaining = self.max_lines - len(shown)
            if remaining <= 0:
                break
            wrapped = console.render_lines(Text(line, style=self.style), options, pad=False)
            consumed += 1
            if len(wrapped) > remaining:
                # Crop the line the budget cuts through, freeing a cell for the
                # marker on the side the drop happened — the START when walking
                # back, the END otherwise. Taking the cell from the other side
                # would delete a character the neighbouring line continues from,
                # so the two visible lines would no longer join up.
                if self.tail:
                    kept = wrapped[-remaining:]
                    _, rest = Segment.divide(kept[0], [1, options.max_width])
                    kept[0] = [ellipsis, *rest]
                else:
                    kept = wrapped[:remaining]
                    kept[-1] = [*Segment.adjust_line_length(kept[-1], crop_width, pad=False), ellipsis]
                shown = kept + shown if self.tail else shown + kept
                break
            shown = wrapped + shown if self.tail else shown + wrapped

        omitted = len(self.lines) - consumed
        # The notice is extra chrome outside the body, not one of the max_lines
        # the caller budgeted — the promised count still renders. It leads when
        # reading from the tail (what was dropped is above) and trails otherwise.
        notice: list[list[Segment]] = []
        if omitted > 0:
            if self.tail:
                label = f"{ELLIPSIS} {omitted} earlier line(s) omitted"
            else:
                label = f"{ELLIPSIS} {omitted} more line(s)"
            notice = console.render_lines(Text(label, style="muted"), options, pad=False)

        for segments in [*notice, *shown] if self.tail else [*shown, *notice]:
            yield from segments
            yield Segment.line()


class _ClampedMarkdown:
    """Model-authored markdown clamped to `max_lines` VISUAL lines.

    Source lines are the wrong unit here: one long paragraph is a single source
    line that wraps to dozens on a narrow terminal, so a source-line cap lets an
    unbounded block through — the same trap `_ClampedOutput` avoids for command
    output. Rendering before counting also removes any need to slice the markup:
    a cut inside a ``` fence would leave the parser swallowing the kept lines.

    Unlike `_ClampedOutput` this renders the whole document up front, because
    markdown has no per-line rendering. That is affordable exactly because the
    body is one LLM message (KB-scale), not a command's unbounded stdout.
    """

    def __init__(self, text: str, *, max_lines: int) -> None:
        self.text = text
        self.max_lines = max_lines

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        lines = console.render_lines(CompactMarkdown(self.text), options, pad=False)
        # Markdown blocks trail a blank line; counting it would spend budget on
        # nothing and report a phantom omitted line.
        while lines and not any(segment.text.strip() for segment in lines[-1]):
            lines.pop()
        omitted = len(lines) - self.max_lines
        for line in lines[: self.max_lines]:
            yield from line
            yield Segment.line()
        if omitted <= 0:
            return
        # Same footer wording as every other capped preview; the full text stays
        # in the tool journal and in the model's context.
        for line in console.render_lines(Text(f"{ELLIPSIS} {omitted} more line(s)", style="muted"), options, pad=False):
            yield from line
            yield Segment.line()
