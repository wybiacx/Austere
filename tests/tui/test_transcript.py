from io import StringIO

from rich.text import Text

from austere.tui.console import create_console
from austere.tui.transcript.model import TranscriptStore
from austere.tui.transcript.render import ansi_rows, render_block


def _text(store, width=60):
    return "\n".join(
        "".join(value for _style, value in row) for block in store.blocks for row in render_block(block, width)
    )


def test_console_publishes_without_writing_and_preserves_margin():
    output = StringIO()
    console = create_console(file=output)
    store = console.transcript = TranscriptStore()
    console.print(Text("hello"), marker="●", marker_style="muted")
    console.line()
    console.print("[literal]", margin=False)
    assert output.getvalue() == ""
    assert _text(store) == "● hello\n  \n[literal]"


def test_offscreen_capture_does_not_publish():
    console = create_console(file=StringIO())
    store = console.transcript = TranscriptStore()
    with console.capture() as capture:
        console.print("preview")
    assert "preview" in capture.get()
    assert not store.blocks
    console.print("committed")
    assert len(store.blocks) == 1


def test_publication_snapshots_mutable_rich_objects():
    console = create_console(file=StringIO())
    store = console.transcript = TranscriptStore()
    text = Text("before")
    console.print(text)
    text.append(" after")
    assert _text(store).strip() == "before"


def test_sources_reflow_at_new_width():
    store = TranscriptStore()
    store.append((Text("one two three four five six"),), {})
    assert len(render_block(store.blocks[0], 8)) > len(render_block(store.blocks[0], 60))


def test_update_remove_and_replace_keep_identities_consistent():
    store = TranscriptStore()
    first = store.append(("first",), {})
    tail = store.append(("tail",), {})
    store.update(tail, ("updated",), {})
    assert store.blocks[-1].version == 1
    store.remove_from(tail)
    assert list(store.positions) == [first]
    replacement = TranscriptStore()
    replacement.append(("replay",), {})
    store.replace(replacement)
    assert store.blocks[0].id > tail
    assert _text(store) == "replay"
    store.clear()
    assert not store.blocks and not store.positions


def test_terminal_controls_are_not_forwarded_as_zero_width_fragments():
    rows = ansi_rows("\x01\x1b[2J\x02safe\x1b]8;;https://example.org\x07link\x1b]8;;\x07\n")
    assert all(style != "[ZeroWidthEscape]" for row in rows for style, _text in row)
    assert all("\x1b" not in value for row in rows for _style, value in row)
