"""Markdown renderers tuned for Austere's terminal transcript."""

from __future__ import annotations

from rich import box
from rich.console import Console, ConsoleOptions, RenderResult
from rich.markdown import (
    BlockQuote,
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

from austere.tui.layout.copying import COPY_DECORATION
from austere.tui.markdown.wrap import CJKText
from austere.tui.theme import GLYPHS, syntax_theme


class CompactParagraph(Paragraph):
    new_line = True

    def on_enter(self, context: MarkdownContext) -> None:
        super().on_enter(context)
        self.text = CJKText(justify="left")


class CompactHeading(Heading):
    new_line = True
    LEVEL_ALIGN = {f"h{level}": "left" for level in range(1, 7)}

    def on_enter(self, context: MarkdownContext) -> None:
        super().on_enter(context)
        self.text = CJKText()


class CompactListElement(ListElement):
    new_line = True


class CompactListItem(ListItem):
    # Rich uses the last closed child to decide the gap before its container.
    new_line = True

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


class CompactBlockQuote(BlockQuote):
    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        # Preserve Rich's layout; only the generated prefix is non-content.
        lines = console.render_lines(self.elements, options.update(width=options.max_width - 4), style=self.style)
        prefix = Segment(GLYPHS["caret"] + " ", self.style + COPY_DECORATION)
        for line in lines:
            yield prefix
            yield from line
            yield Segment.line()


class CompactHorizontalRule(HorizontalRule):
    new_line = True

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

    new_line = True

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        # Remove only the fence's final line terminator, not code whitespace.
        code = str(self.text).removesuffix("\n")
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
    new_line = True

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
                # Inline code keeps its own color and weight inside a header.
                heading.stylize_before("markdown.table.header")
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
    """Rich Markdown with one blank line between top-level blocks.

    Element spacing handles whole documents and blocks within a streamed chunk;
    the display layer only supplies the gap between independently rendered chunks.
    Lists keep their item layout, and code blocks have no surrounding box padding.
    """

    elements = {
        **Markdown.elements,
        "paragraph_open": CompactParagraph,
        "heading_open": CompactHeading,
        "fence": CompactCodeBlock,
        "code_block": CompactCodeBlock,
        "blockquote_open": CompactBlockQuote,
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
        code_theme: str | None = None,
        justify: str | None = None,
        style: str = "none",
        hyperlinks: bool = True,
        inline_code_lexer: str | None = None,
        inline_code_theme: str | None = None,
    ) -> None:
        super().__init__(
            markup,
            code_theme=syntax_theme() if code_theme is None else code_theme,
            justify=justify,
            style=style,
            hyperlinks=hyperlinks,
            inline_code_lexer=inline_code_lexer,
            inline_code_theme=inline_code_theme,
        )

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        pending_line: Segment | None = None
        emitted_any = False
        # Rich's spacing flag survives closing children even before the first
        # container is rendered. That leading gap is synthetic, unlike a blank
        # first line inside a fenced code block, which must remain untouched.
        starts_container = bool(self.parsed) and self.parsed[0].type in {
            "bullet_list_open",
            "ordered_list_open",
            "blockquote_open",
            "table_open",
        }

        for segment in super().__rich_console__(console, options):
            if _is_line(segment):
                if pending_line is not None and emitted_any:
                    yield pending_line
                pending_line = segment
                continue

            if pending_line is not None:
                if emitted_any or not starts_container:
                    yield pending_line
                pending_line = None

            yield segment
            emitted_any = True

        if pending_line is not None:
            yield pending_line


def _is_line(segment: Segment) -> bool:
    return not segment.control and segment.text == "\n"
