"""The framed background panel's viewport (controls/panel.py, D48)."""

from __future__ import annotations

from austere.tui.controls.panel import PanelBlock, overflow_note, visible_blocks


def _blocks(*sizes: int) -> list[PanelBlock]:
    return [PanelBlock(tuple([("", f"b{index}r{row}")] for row in range(size))) for index, size in enumerate(sizes)]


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
