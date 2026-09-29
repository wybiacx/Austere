import pytest

from austere.tui.display import DisplayManager
from austere.tui.transcript.model import TranscriptStore
from austere.tui.transcript.render import render_block


def _text(store):
    return "\n".join("".join(text for _style, text in row) for block in store.blocks for row in render_block(block, 80))


def test_unstable_tail_is_visible_and_updated_in_place(recording_console):
    store = recording_console.transcript = TranscriptStore()
    display = DisplayManager()
    display.feed_markdown("hello")
    assert display.flush_deferred_markdown()
    block_id = store.blocks[0].id
    assert "hello" in _text(store)
    display.feed_markdown(" world")
    display.flush_deferred_markdown()
    assert store.blocks[0].id == block_id
    assert "hello world" in _text(store)
    assert _text(store).count("hello") == 1
    display.hide()
    assert _text(store).count("hello") == 1


@pytest.mark.parametrize(
    "source",
    [
        "First paragraph.\n\nSecond paragraph.\n\nLast line",
        "# Heading\n\n- first\n\n  continuation\n\n- second\n\nEnd",
        "```python\nprint('hi')\nprint('bye')\n```\n\nDone",
        "| a | b |\n|---|---|\n| 1 | 2 |\n\nEnd",
    ],
)
def test_fullscreen_stream_matches_text_final_output(recording_console, source):
    plain = DisplayManager()
    plain.feed_markdown(source)
    plain.hide()
    expected = recording_console.export_text().splitlines()
    store = recording_console.transcript = TranscriptStore()
    display = DisplayManager()
    for offset in range(0, len(source), 3):
        display.feed_markdown(source[offset : offset + 3])
        display.flush_deferred_markdown()
    display.hide()
    assert [line.rstrip() for line in _text(store).splitlines()] == [line.rstrip() for line in expected]


def test_retry_removes_only_attempt_blocks_including_stable_prefix(recording_console):
    store = recording_console.transcript = TranscriptStore()
    recording_console.print("earlier turn")
    display = DisplayManager()
    display.feed_markdown("discarded prefix\n\ndiscarded tail")
    display.flush_deferred_markdown()
    recording_console.print("background notice")
    assert display.discard_stream() is False
    text = _text(store)
    assert "discarded" not in text
    assert "earlier turn" in text and "background notice" in text
    display.feed_markdown("replacement")
    display.hide()
    assert _text(store).count("replacement") == 1


def test_unchanged_tick_keeps_stream_block_version(recording_console):
    store = recording_console.transcript = TranscriptStore()
    display = DisplayManager()
    display.feed_markdown("tail")
    display.flush_deferred_markdown()
    revision = store.revision
    assert display.flush_deferred_markdown() is False
    assert store.revision == revision
    display.hide()
