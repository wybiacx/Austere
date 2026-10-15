"""The framed background panel's viewport (controls/panel.py, D48)."""

from __future__ import annotations

import pytest

from austere.tui.controls.panel import PanelBlock, PanelView, _PanelBody, overflow_note, visible_blocks


def _blocks(*sizes: int) -> list[PanelBlock]:
    return [PanelBlock(tuple([("", f"b{index}r{row}")] for row in range(size))) for index, size in enumerate(sizes)]


def _body(*sizes: int) -> _PanelBody:
    view = PanelView(title=[], legend=(), blocks=lambda _width: _blocks(*sizes), selected=0)
    return _PanelBody(lambda: view)


@pytest.mark.parametrize(
    ("sizes", "expected"),
    [
        ((1,), 3),  # one shell row: the three-row floor, two blank rows
        ((2,), 3),  # one subagent block: two rows plus the blank one
        ((2, 1, 2), 6),  # five content rows plus the blank one
    ],
)
def test_body_prefers_a_three_row_floor_and_one_blank_row_under_the_tasks(sizes, expected):
    assert _body(*sizes).preferred_height(80, 40, False, None) == expected


def test_a_body_clipped_to_its_content_shows_every_row_without_padding():
    # At the cap the Window hands the body exactly the content rows: the
    # blank row is what gives way, never a task row.
    content = _body(2, 1, 2).create_content(80, 5)
    assert [content.get_line(index)[0][1] for index in range(content.line_count)] == [
        "b0r0",
        "b0r1",
        "b1r0",
        "b2r0",
        "b2r1",
    ]


def _names(rows) -> list[str]:
    return [row[0][1] for row in rows]


def test_everything_fits_with_nothing_hidden():
    rows, above, below = visible_blocks(_blocks(2, 1, 2), 0, 8)
    assert _names(rows) == ["b0r0", "b0r1", "b1r0", "b2r0", "b2r1"]
    assert (above, below) == (0, 0)


def test_only_whole_blocks_are_shown_and_the_rest_is_counted():
    # A block's ⎿ line is never cut off from its head.
    rows, above, below = visible_blocks(_blocks(2, 1, 2), 0, 4)
    assert _names(rows) == ["b0r0", "b0r1", "b1r0"]
    assert (above, below) == (0, 1)


def test_the_selected_block_scrolls_into_view_whole():
    rows, above, below = visible_blocks(_blocks(2, 1, 2), 2, 4)
    assert _names(rows) == ["b1r0", "b2r0", "b2r1"]
    assert (above, below) == (1, 0)


def test_a_selected_block_taller_than_the_viewport_keeps_its_head():
    rows, above, below = visible_blocks(_blocks(1, 3), 1, 2)
    assert _names(rows) == ["b1r0", "b1r1"]
    assert (above, below) == (1, 0)


def test_out_of_range_selection_clamps_and_empty_input_is_empty():
    rows, _above, _below = visible_blocks(_blocks(1, 1), 9, 1)
    assert _names(rows) == ["b1r0"]
    assert visible_blocks([], 0, 5) == ([], 0, 0)


def test_overflow_note_names_both_directions():
    assert overflow_note(0, 0) == ""
    assert overflow_note(0, 2) == "↓ 2 more"
    assert overflow_note(1, 2) == "↑ 1 more · ↓ 2 more"
