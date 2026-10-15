"""行数钳制的可渲染体：命令行、命令输出、任意 renderable 各一份。

预算单位一律是**视觉行**（D18）——源行拦不住单行 1000 字符撑开的
块。三者互不引用；折叠方向与「逐行渲染 vs 整体渲染」的取舍见各自 docstring。
"""

from __future__ import annotations

from collections.abc import Sequence

from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, RenderableType, RenderResult
from rich.segment import Segment
from rich.text import Text

from austere.tui.layout import ELLIPSIS, omitted_earlier_note, omitted_more_note
from austere.tui.layout.ansi import output_lines
from austere.tui.layout.copying import reverse_text_clusters, text_clusters


def _preview_window(text: str, cells: int, *, tail: bool) -> tuple[str, bool]:
    cells = max(1, cells)
    if text.isascii():
        return (text[-cells:] if tail else text[:cells]), len(text) > cells
    clusters = reverse_text_clusters(text) if tail else text_clusters(text)
    kept = []
    used_cells = used_chars = 0
    for _start, _end, cluster in clusters:
        size = cell_len(cluster)
        # A single glyph may contain arbitrarily many combining characters.
        # Such a glyph is omitted as a unit, not handed to Rich in full.
        if used_cells + size > cells or used_chars + len(cluster) > cells * 8:
            return "".join(reversed(kept) if tail else kept), True
        kept.append(cluster)
        used_cells += size
        used_chars += len(cluster)
    return "".join(reversed(kept) if tail else kept), False


COMMAND_MAX_WIDTH = 100


class ClampedCommand:
    """Plain-text command body wrapped and clamped to at most `max_lines`
    visual lines; an over-long command is cropped with a trailing …. The live
    toolbar renders the running command through this same primitive at the same
    width (`live.tool_tail._clamped_command_lines`), so the live→committed
    handoff never reflows.

    The wrap width is capped at `COMMAND_MAX_WIDTH` columns (D54): on a wide
    terminal a command otherwise runs edge to edge. The cap lives here, in the
    one primitive both faces render through, so they cannot disagree.

    Embedded newlines and whitespace runs collapse to single spaces *before*
    wrapping, so a multi-line command flows as one logical line and the two-line
    clamp never silently drops a trailing line (e.g. a script's closing `done`).
    The full multi-line form stays visible in the approval panel and the tool
    journal; this transcript body is a compact summary."""

    def __init__(self, command: str, *, max_lines: int = 2) -> None:
        self.command = " ".join(command.split())
        self.max_lines = max_lines

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        options = options.update_width(min(options.max_width, COMMAND_MAX_WIDTH))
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


class ClampedOutput:
    """Command output clamped to `max_lines`, counted after wrapping so a
    single 1000-char line can't blow the block open.

    Direction follows what the output is worth reading for. A successful
    command leads with its subject (`ls`, `git log`, `cat`), so the default
    keeps the HEAD and folds the rest into a footer below. A FAILING command
    is read for its diagnosis, and the execution tools put that at the end —
    `_format_output` appends stderr after stdout, so a traceback is structurally
    the last thing in the text. `tail=True` keeps those last lines instead and
    moves the notice above them, so a failed block always carries its reason.

    Either way the omitted remainder stays in the tool journal and in the
    model's context, which always receive the full text.

    Lines are rendered one at a time and the walk stops at the budget, so a
    10k-line output never renders 10k lines to show 4. A line the budget cuts
    mid-way is cropped with a … (same idiom as `ClampedCommand`) and counts as
    shown, so the notice only tallies lines with nothing on screen.
    """

    def __init__(
        self,
        text: str | Sequence[str | Text],
        *,
        max_lines: int,
        style: str = "body",
        tail: bool = False,
        extra_omitted: int = 0,
        bounded: bool = False,
        ansi_output: bool = False,
    ) -> None:
        # A caller that already HAS its lines (the streamed output window's ring
        # buffer) passes the sequence instead of rejoined text: `str.splitlines`
        # also breaks on \f, \v, \x85 and U+2028, which the stream normalizer
        # (\r\n → \n only) never treats as line ends. Re-splitting would cut a
        # buffered line in two — dropping its head off the tail window — and
        # make the footer count lines the buffer never held.
        lines = (text or "").splitlines() if isinstance(text, str) else list(text)
        self.lines = output_lines(lines) if ansi_output else lines
        self.max_lines = max_lines
        self.style = style
        self.tail = tail
        self.bounded = bounded
        # Lines the CALLER already dropped before handing the text over — the
        # streamed output window keeps a bounded ring buffer, so its earliest
        # lines are gone by the time this renders. They belong in the footer's
        # count: what the reader is told is missing must be everything missing,
        # not just the part this renderable happened to see.
        self.extra_omitted = max(0, extra_omitted)

    def omitted_count(self, console: Console, options: ConsoleOptions) -> int:
        """How many lines this clamp would drop at `options`' width.

        The streamed output window's head says whether it is showing everything,
        and that verdict must match the footer below it — so both come from this
        one walk instead of two estimates. Cheap: the walk stops at the budget,
        so it renders a handful of lines, not the whole buffer."""
        return self._clamp(console, options)[1]

    def _clamp(self, console: Console, options: ConsoleOptions) -> tuple[list[list[Segment]], int]:
        # The marker carries the body's own style, whatever the caller chose —
        # a … in some other color would read as unrelated to the line it crops.
        # (Failure bodies are `body` like every other one since D28, but the
        # style stays a parameter, so this must not assume a value.)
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
            plain = line.plain if isinstance(line, Text) else line
            preview, cropped = (
                _preview_window(plain, options.max_width * remaining, tail=self.tail)
                if self.bounded
                else (plain, False)
            )
            if isinstance(line, Text):
                start = len(plain) - len(preview) if self.tail else 0
                styled = line[start : start + len(preview)]
                styled.style = self.style
            else:
                styled = Text(preview, style=self.style)
            wrapped = console.render_lines(styled, options, pad=False) or [[]]
            consumed += 1
            if cropped or len(wrapped) > remaining:
                # Crop the line the budget cuts through, freeing a cell for the
                # marker on the side the drop happened — the START when walking
                # back, the END otherwise. Taking the cell from the other side
                # would delete a character the neighbouring line continues from,
                # so the two visible lines would no longer join up.
                if self.tail:
                    kept = wrapped[-remaining:]
                    if Segment.get_line_length(kept[0]) == 0:
                        rest = []
                    else:
                        _, rest = Segment.divide(kept[0], [1, options.max_width])
                    kept[0] = [ellipsis, *rest]
                else:
                    kept = wrapped[:remaining]
                    kept[-1] = [*Segment.adjust_line_length(kept[-1], crop_width, pad=False), ellipsis]
                shown = kept + shown if self.tail else shown + kept
                break
            shown = wrapped + shown if self.tail else shown + wrapped

        return shown, len(self.lines) - consumed + self.extra_omitted

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        shown, omitted = self._clamp(console, options)
        # The notice is extra chrome outside the body, not one of the max_lines
        # the caller budgeted — the promised count still renders. It leads when
        # reading from the tail (what was dropped is above) and trails otherwise.
        notice: list[list[Segment]] = []
        if omitted > 0:
            label = omitted_earlier_note(omitted) if self.tail else omitted_more_note(omitted)
            notice = console.render_lines(Text(label, style="muted"), options, pad=False)

        for segments in [*notice, *shown] if self.tail else [*shown, *notice]:
            yield from segments
            yield Segment.line()


class ClampedRenderable:
    """Any renderable clamped to `max_lines` VISUAL lines (markdown, syntax…).

    Source lines are the wrong unit here: one long paragraph is a single source
    line that wraps to dozens on a narrow terminal, so a source-line cap lets an
    unbounded block through — the same trap `ClampedOutput` avoids for command
    output. Rendering before counting also removes any need to slice the input:
    a cut inside a ``` fence would leave the parser swallowing the kept lines,
    and a cut inside highlighted source would drop the lexer's state with it.

    Unlike `ClampedOutput` this renders the whole body up front, because
    markdown and syntax have no per-line rendering. That is affordable exactly
    because these bodies are one LLM message or one file preview (KB-scale),
    not a command's unbounded stdout — which is why the two coexist.
    """

    def __init__(self, body: RenderableType, *, max_lines: int, extra_omitted: int = 0) -> None:
        self.body = body
        self.max_lines = max_lines
        # Lines the CALLER cut before building `body` — same contract as
        # `ClampedOutput.extra_omitted`: rendering a bounded prefix is what
        # keeps a whole-body renderable affordable, and the footer still has to
        # name the whole remainder, not just the part this walk saw.
        self.extra_omitted = max(0, extra_omitted)

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        lines = console.render_lines(self.body, options, pad=False)
        # Markdown blocks trail a blank line (syntax bodies can too); counting
        # it would spend budget on nothing and report a phantom omitted line.
        while lines and not any(segment.text.strip() for segment in lines[-1]):
            lines.pop()
        omitted = len(lines) - self.max_lines + self.extra_omitted
        for line in lines[: self.max_lines]:
            yield from line
            yield Segment.line()
        if omitted <= 0:
            return
        # Same footer wording as every other capped preview; the full text stays
        # in the tool journal and in the model's context.
        for line in console.render_lines(Text(omitted_more_note(omitted), style="muted"), options, pad=False):
            yield from line
            yield Segment.line()
