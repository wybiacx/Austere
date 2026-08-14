from __future__ import annotations

import pytest
from rich.text import Text

from austere.tui.blocks import _block, _branch_row
from austere.tui.console import OUTPUT_MARGIN_COLUMNS
from austere.tui.layout import omitted_earlier_note, omitted_more_note

_MARGIN = " " * OUTPUT_MARGIN_COLUMNS


def _lines(console) -> list[str]:
    return console.export_text().splitlines()


def test_branch_form_hangs_the_body_directly_under_the_head(recording_console):
    # The default block: head, then the body on a ⎿ branch with no blank
    # between them — the command → output grammar.
    recording_console.print(_block(Text("Bash · echo"), Text("hello\nworld")))

    assert _lines(recording_console) == [
        f"{_MARGIN}Bash · echo",
        f"{_MARGIN}⎿ hello",
        f"{_MARGIN}  world",
    ]


def test_rule_form_separates_the_head_with_a_blank_and_a_rail(recording_console):
    recording_console.print(_block(Text("Read"), Text("path: a.py"), form="rule"))

    assert _lines(recording_console) == [
        f"{_MARGIN}Read",
        _MARGIN,
        f"{_MARGIN}│ path: a.py",
    ]


def test_bare_form_keeps_the_blank_but_drops_the_rail(recording_console):
    # Approval detail bodies: the panel already draws the boundary, so the
    # block only owes the separating blank.
    recording_console.print(_block(Text("new file"), Text("content"), form="bare"))

    assert _lines(recording_console) == [f"{_MARGIN}new file", _MARGIN, f"{_MARGIN}content"]


def test_block_without_a_body_is_just_the_head():
    head = Text("Read · a.py")
    assert _block(head) is head


def test_block_rejects_an_unknown_form():
    with pytest.raises(ValueError):
        _block(Text("head"), Text("body"), form="boxed")


@pytest.mark.parametrize("form", ["rule", "bare"])
@pytest.mark.parametrize("kwargs", [{"indent": 2}, {"fill": False}])
def test_block_rejects_branch_only_arguments_on_other_forms(form, kwargs):
    # indent/fill steer the ⎿ branch and do nothing to a │ rail or a bare body.
    # Accepting them silently would let a caller believe it set an indent it
    # never got.
    with pytest.raises(ValueError):
        _block(Text("head"), Text("body"), form=form, **kwargs)


def test_branch_row_indent_aligns_under_a_two_space_body(recording_console):
    # `indent` shifts the connector right so it lines up with an indented body
    # above it (the bash block's command line). Trailing fill is the next test's
    # subject; here only the leading shape matters.
    recording_console.print(_branch_row(Text("hello"), indent=2))

    assert [line.rstrip() for line in _lines(recording_console)] == [f"{_MARGIN}  ⎿ hello"]


def test_branch_row_fill_decides_only_the_trailing_whitespace(recording_console):
    # The two indent routes differ in ONE way: Padding fills each line out to
    # the right edge, BranchRuled's own indent does not. Committed blocks take
    # the filled route, the live output window the unfilled one — a value
    # difference the 8B pass is meant to settle, recorded here so a change to
    # either route cannot pass unnoticed.
    recording_console.width = 24

    with recording_console.capture() as filled:
        recording_console.print(_branch_row(Text("hello"), indent=2), margin=False)
    with recording_console.capture() as unfilled:
        recording_console.print(_branch_row(Text("hello"), indent=2, fill=False), margin=False)

    assert filled.get() == "  ⎿ hello               \n"
    assert unfilled.get() == "  ⎿ hello\n"


def test_omitted_more_note_counts_what_is_below():
    assert omitted_more_note(3) == "… 3 more line(s)"
    assert omitted_more_note(12, noun="diff line(s)") == "… 12 more diff line(s)"


def test_omitted_earlier_note_leads_when_reading_from_the_tail():
    assert omitted_earlier_note(4) == "… 4 earlier line(s) omitted"
    # A scrolling window has thrown its earliest lines away and can only say
    # that something is gone.
    assert omitted_earlier_note() == "… earlier output omitted"
