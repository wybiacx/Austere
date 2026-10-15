from threading import Event

import pytest
from rich.markdown import BlockQuote
from rich.rule import Rule
from rich.segment import Segment
from rich.text import Text

from austere.tui.blocks.activity import ToolActivity
from austere.tui.blocks.clamp import COMMAND_MAX_WIDTH, ClampedOutput
from austere.tui.blocks.execution_details import ExecutionDetails
from austere.tui.console import OutputMargin
from austere.tui.layout.rules import left_ruled
from austere.tui.markdown import CompactMarkdown
from austere.tui.transcript import copy_map as copy_module
from austere.tui.transcript.copy_map import CopyCancelled, render_copy_layout
from austere.tui.transcript.model import TranscriptStore
from austere.tui.transcript.render import render_block


def _layout(body, width):
    store = TranscriptStore()
    store.append((body,), {})
    block = store.blocks[0]
    layout = render_copy_layout(block, width)
    ordinary = render_block(block, width)
    assert ["".join(value for _, value in row) for row in layout.rows] == [
        "".join(value for _, value in row) for row in ordinary
    ]
    # Compare styles per character, not segment boundaries (metadata splits
    # segments without changing the presentation).
    assert [[style for style, text in row for _ in text] for row in layout.rows] == [
        [style for style, text in row for _ in text] for row in ordinary
    ]
    return layout


def _all(layout):
    return layout.extract((0, 0), (len(layout.rows) - 1, len(layout.characters[-1])))


@pytest.mark.parametrize("width", [12, 24, 80])
@pytest.mark.parametrize(
    "source",
    [
        "alpha beta gamma delta",
        "中文段落没有凭空添加的空格。",
        "  first line\n\n    second line",
        "e\u0301 family 👩‍👧 end",
    ],
)
def test_copy_plain_text_recovers_soft_wrap_and_preserves_source_lines(source, width):
    assert _all(_layout(OutputMargin(Text(source), 2), width)) == source


@pytest.mark.parametrize("width", [16, 32, 80])
@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("**alpha** beta gamma delta", "alpha beta gamma delta"),
        ("中文 **加粗** 与 `inline_code` 接在一起。", "中文 加粗 与 inline_code 接在一起。"),
        ("First\nsecond  \nthird\n\nFourth", "First second\nthird\n\nFourth"),
        (
            "```python\n    value = 'long string with spaces'\n\n    print(value)\n```",
            "    value = 'long string with spaces'\n\n    print(value)",
        ),
        ("- alpha beta gamma delta\n- second item", "- alpha beta gamma delta\n- second item"),
    ],
)
def test_copy_markdown_returns_logical_body(source, expected, width):
    assert _all(_layout(OutputMargin(CompactMarkdown(source), 2), width)) == expected


@pytest.mark.parametrize("width", [20, 80])
@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("> alpha beta gamma delta", "alpha beta gamma delta"),
        ("> > alpha beta gamma delta", "alpha beta gamma delta"),
        # Rich's quote layout separates paragraphs by one hard line break.
        ("> first paragraph\n>\n> second paragraph", "first paragraph\nsecond paragraph"),
        ("> first  \n> second", "first\nsecond"),
        ("> real ▌ symbol", "real ▌ symbol"),
        ("> ```text\n>     alpha beta gamma delta\n>\n>     end\n> ```", "    alpha beta gamma delta\n\n    end"),
    ],
)
def test_copy_quote_recovers_body_without_generated_prefixes(source, expected, width):
    assert _all(_layout(OutputMargin(CompactMarkdown(source), 2), width)) == expected


@pytest.mark.parametrize("width", [20, 80])
@pytest.mark.parametrize("source", ["> alpha beta gamma delta", "> > nested **quote**", "> first\n>\n> second"])
def test_quote_decoration_metadata_preserves_original_rich_display(source, width):
    class OriginalQuoteMarkdown(CompactMarkdown):
        elements = {**CompactMarkdown.elements, "blockquote_open": BlockQuote}

    store = TranscriptStore()
    store.append((OutputMargin(OriginalQuoteMarkdown(source), 2),), {})
    store.append((OutputMargin(CompactMarkdown(source), 2),), {})
    assert render_block(store.blocks[0], width) == render_block(store.blocks[1], width)


def test_rule_decorations_do_not_interrupt_soft_wrap():
    text = "long output with several words and no hard break"
    assert _all(_layout(OutputMargin(left_ruled(Text(text)), 2), 18)) == text


def test_copy_does_not_restore_clamped_source():
    source = "visible words " * 10 + "HIDDEN SECRET"
    copied = _all(_layout(ClampedOutput(source, max_lines=2), 20))
    assert "HIDDEN SECRET" not in copied
    assert "visible" in copied
    assert len(copied) < len(source)


def test_copy_sanitizes_terminal_controls():
    copied = _all(_layout(Text("safe\x1b[2Jtext\x1b]8;;https://example.org\x07link"), 80))
    assert "\x1b" not in copied
    assert "\x07" not in copied


def test_copy_never_reconstructs_a_missing_non_whitespace_span():
    class CroppedMiddle:
        def __rich_console__(self, console, options):
            rows = console.render_lines(Text("first HIDDEN last"), options.update(width=6), pad=False)
            yield from rows[0]
            yield Segment.line()
            yield from rows[-1]

    # The first source line's space is visible, not layout padding.
    assert _all(_layout(CroppedMiddle(), 20)) == "first \nlast"


def test_table_structure_does_not_merge_different_columns():
    source = "| A | B |\n|---|---|\n| alpha beta gamma | delta epsilon zeta |"
    layout = _layout(CompactMarkdown(source), 24)
    copied = _all(layout)
    visible = "\n".join("".join(text for _style, text in row) for row in layout.rows)
    assert copied == visible


def test_renderers_do_not_mutate_published_rule_title():
    store = TranscriptStore()
    store.append((Rule(Text("first\n\tsecond")),), {})
    block = store.blocks[0]
    expected = block.objects[0].title.plain
    render_block(block, 40)
    render_copy_layout(block, 40)
    assert block.objects[0].title.plain == expected


def test_source_mapping_checks_cancellation_inside_a_large_text(monkeypatch):
    cancel = Event()
    original = copy_module.text_clusters
    visited = []

    def clusters(text):
        for index, cluster in enumerate(original(text)):
            visited.append(index)
            if index == 300:
                cancel.set()
            yield cluster

    monkeypatch.setattr(copy_module, "text_clusters", clusters)
    store = TranscriptStore()
    store.append((Text("x" * 2_000),), {})
    with pytest.raises(CopyCancelled):
        render_copy_layout(store.blocks[0], 80, cancel=cancel)
    assert max(visited) <= 512


def test_partial_selection_keeps_only_selected_characters():
    layout = _layout(Text("alpha beta gamma"), 10)
    assert layout.extract((0, 2), (1, 3)) == "pha beta gam"


_LONG_COMMAND = "uv run pytest " + " ".join(f"tests/tui/test_module_{index:02d}.py" for index in range(12))


@pytest.mark.parametrize(
    "expanded",
    [
        ExecutionDetails(Text("Bash · run"), _LONG_COMMAND, "", ready=True),
        ToolActivity("Bash · run", 0.0, command=_LONG_COMMAND, command_lines=None),
    ],
    ids=["ctrl-o-details", "running-expanded"],
)
def test_expanded_command_wraps_at_the_cap_and_copies_whole(expanded):
    # D54: Ctrl+O shows the whole command at the folded form's width cap; the
    # extra wrap points are soft, so copying returns the command unbroken.
    layout = _layout(OutputMargin(expanded, 2), 200)
    rows = ["".join(value for _, value in row).rstrip() for row in layout.rows]
    command_rows = [row for row in rows if "tests/tui/test_module_" in row]
    assert len(command_rows) >= 2
    assert all(len(row.strip()) <= COMMAND_MAX_WIDTH for row in command_rows)
    assert _LONG_COMMAND in _all(layout)
