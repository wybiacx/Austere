"""Markdown renderers tuned for Austere's terminal transcript."""

from __future__ import annotations

from rich import box
from rich.console import Console, ConsoleOptions, RenderResult
from rich.markdown import (
    CodeBlock,
    Heading,
    HorizontalRule,
    ListElement,
    ListItem,
    Markdown,
    MarkdownContext,
    Paragraph,
    TableDataElement,
    TableElement,
)
from rich.rule import Rule
from rich.segment import Segment
from rich.syntax import Syntax
from rich.table import Table

from austere.tui.markdown.wrap import CJKText


class CompactParagraph(Paragraph):
    new_line = False

    def on_enter(self, context: MarkdownContext) -> None:
        super().on_enter(context)
        self.text = CJKText(justify="left")


class CompactHeading(Heading):
    new_line = False
    LEVEL_ALIGN = {f"h{level}": "left" for level in range(1, 7)}

    def on_enter(self, context: MarkdownContext) -> None:
        super().on_enter(context)
        self.text = CJKText()


class CompactListElement(ListElement):
    new_line = True


class CompactListItem(ListItem):
    new_line = False

    def render_bullet(self, console: Console, options: ConsoleOptions) -> RenderResult:
        render_options = options.update(width=options.max_width - 3)
        lines = console.render_lines(self.elements, render_options, style=self.style)
        bullet_style = console.get_style("markdown.item.bullet", default="none")

        bullet = Segment(" - ", bullet_style)
        padding = Segment(" " * 3, bullet_style)
        new_line = Segment("\n")
        for index, line in enumerate(lines):
            yield bullet if index == 0 else padding
            yield from line
            yield new_line


class CompactHorizontalRule(HorizontalRule):
    new_line = False

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        style = console.get_style("markdown.hr", default="none")
        yield Rule(style=style, characters="-")


class CompactCodeBlock(CodeBlock):
    """Render fenced Markdown code with Pygments syntax highlighting.

    ``self.lexer_name`` is set by Rich from the fence info string
    (e.g. `` ```python `` → ``"python"``).  Bare fences default to
    ``"text"``, which ``Syntax`` renders as plain text.

    ``background_color=None`` is deliberate: a fenced block shares the
    transcript's background and is told apart by its highlighting alone. That
    is why the ``markdown.code_block`` theme key never lands here — it exists
    only to neutralize Rich's ``cyan on black`` default should this renderer
    ever stop overriding ``CodeBlock`` (see ``theme.py``).
    """

    new_line = False

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        code = str(self.text).rstrip()
        if not code:
            return
        yield Syntax(
            code,
            self.lexer_name,
            theme=self.theme,
            background_color=None,
            line_numbers=False,
            word_wrap=True,
            padding=(0, 0, 0, 0),
        )


class CompactTableElement(TableElement):
    new_line = False

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        table = Table(
            box=box.SQUARE,
            padding=(0, 1),
            pad_edge=True,
            style="markdown.table.border",
            show_edge=True,
            show_lines=True,
            collapse_padding=False,
        )

        if self.header is not None and self.header.row is not None:
            for column in self.header.row.cells:
                heading = column.content.copy()
                heading.stylize("markdown.table.header")
                table.add_column(heading, overflow="fold")

        if self.body is not None:
            for row in self.body.rows:
                row_content = [element.content for element in row.cells]
                table.add_row(*row_content)

        yield table


class CompactTableDataElement(TableDataElement):
    def __init__(self, justify: str) -> None:
        super().__init__(justify)
        self.content = CJKText("", justify=justify)


class CompactMarkdown(Markdown):
    """Rich Markdown without implicit block padding.

    The streaming display layer already decides when to preserve a blank source
    separator. Rich's default Markdown also inserts padding between block
    renderables, which doubles visible blank lines in streamed transcripts.
    """

    elements = {
        **Markdown.elements,
        "paragraph_open": CompactParagraph,
        "heading_open": CompactHeading,
        "fence": CompactCodeBlock,
        "code_block": CompactCodeBlock,
        "hr": CompactHorizontalRule,
        "bullet_list_open": CompactListElement,
        "ordered_list_open": CompactListElement,
        "list_item_open": CompactListItem,
        "table_open": CompactTableElement,
        "td_open": CompactTableDataElement,
        "th_open": CompactTableDataElement,
    }

    def __init__(
        self,
        markup: str,
        code_theme: str = "ansi_dark",
        justify: str | None = None,
        style: str = "none",
        hyperlinks: bool = True,
        inline_code_lexer: str | None = None,
        inline_code_theme: str | None = None,
    ) -> None:
        super().__init__(
            markup,
            code_theme=code_theme,
            justify=justify,
            style=style,
            hyperlinks=hyperlinks,
            inline_code_lexer=inline_code_lexer,
            inline_code_theme=inline_code_theme,
        )

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        pending_line: Segment | None = None
        emitted_any = False

        for segment in super().__rich_console__(console, options):
            if _is_line(segment):
                if pending_line is not None and emitted_any:
                    yield pending_line
                pending_line = segment
                continue

            if pending_line is not None:
                if emitted_any or not _starts_table(segment):
                    yield pending_line
                pending_line = None

            yield segment
            emitted_any = True

        if pending_line is not None:
            yield pending_line


def _is_line(segment: Segment) -> bool:
    return not segment.control and segment.text == "\n"


def _starts_table(segment: Segment) -> bool:
    return not segment.control and segment.text.startswith("┌")
