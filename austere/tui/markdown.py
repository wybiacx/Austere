"""Markdown renderers tuned for Austere's terminal transcript."""

from __future__ import annotations

from rich import box
from rich.console import Console, ConsoleOptions, RenderResult
from rich.markdown import (
    Heading,
    HorizontalRule,
    ListElement,
    ListItem,
    Markdown,
    Paragraph,
    TableElement,
)
from rich.rule import Rule
from rich.table import Table


class CompactParagraph(Paragraph):
    new_line = False


class CompactHeading(Heading):
    new_line = False


class CompactListElement(ListElement):
    new_line = False


class CompactListItem(ListItem):
    new_line = False


class CompactHorizontalRule(HorizontalRule):
    new_line = False

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        style = console.get_style("markdown.hr", default="none")
        yield Rule(style=style, characters="-")


class CompactTableElement(TableElement):
    new_line = False

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        table = Table(
            box=box.SIMPLE,
            pad_edge=False,
            style="markdown.table.border",
            show_edge=False,
            collapse_padding=True,
        )

        if self.header is not None and self.header.row is not None:
            for column in self.header.row.cells:
                heading = column.content.copy()
                heading.stylize("markdown.table.header")
                table.add_column(heading)

        if self.body is not None:
            for row in self.body.rows:
                row_content = [element.content for element in row.cells]
                table.add_row(*row_content)

        yield table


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
        "hr": CompactHorizontalRule,
        "bullet_list_open": CompactListElement,
        "ordered_list_open": CompactListElement,
        "list_item_open": CompactListItem,
        "table_open": CompactTableElement,
    }
