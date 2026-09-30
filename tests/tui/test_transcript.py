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


def test_append_precedes_status_and_tasks_without_replacing_their_ids():
    store = TranscriptStore()
    tasks = store.set_tail("tasks", ("todo",), {})
    status = store.set_tail("status", ("working",), {})
    first = store.append(("first",), {})
    second = store.append(("second",), {})
    assert [block.id for block in store.blocks] == [first, second, status, tasks]
    assert store.positions == {first: 0, second: 1, status: 2, tasks: 3}
    store.finish_tail("status", ("done",), {})
    third = store.append(("third",), {})
    assert [block.id for block in store.blocks] == [first, second, status, third, tasks]
    assert store.set_tail("tasks", ("updated todo",), {}) == tasks


def test_pinned_frame_keeps_suffix_order_while_new_content_arrives():
    store = TranscriptStore()
    first = store.append(("before",), {})
    status = store.set_tail("status", ("working",), {})
    tasks = store.set_tail("tasks", ("todo",), {})
    pinned = store.pin()
    store.append(("new",), {})
    store.update(first, ("changed",), {})
    store.finish_tail("status", ("done",), {})
    store.append(("another",), {})
    store.set_tail("tasks", ("new todo",), {})
    snapshot = pinned.snapshot()
    assert [block.id for block in snapshot.blocks] == [first, status, tasks]
    assert _text(snapshot) == "before\nworking\ntodo"
    assert snapshot.positions == {first: 0, status: 1, tasks: 2}


def test_removing_abandoned_body_tail_preserves_status_and_tasks():
    store = TranscriptStore()
    first = store.append(("first",), {})
    abandoned = store.append(("abandoned",), {})
    status = store.set_tail("status", ("working",), {})
    tasks = store.set_tail("tasks", ("todo",), {})
    store.remove_from(abandoned)
    assert [block.id for block in store.blocks] == [first, status, tasks]
    store.set_tail("tasks", None)
    assert [block.id for block in store.blocks] == [first, status]


def test_details_are_owned_and_survive_updates_snapshots_and_replace():
    store = TranscriptStore()
    detail = Text("full command")
    block_id = store.append(("summary",), {}, details=(detail,))
    detail.append(" changed by caller")
    store.update(block_id, ("final summary",), {})
    assert store.blocks[0].for_display(True).render_inputs()[0][0].plain == "full command"
    store.set_expanded(True)
    snapshot = store.pin().snapshot()
    assert snapshot.expanded
    assert snapshot.blocks[0].details is store.blocks[0].details
    replacement = TranscriptStore()
    replacement.replace(snapshot)
    assert not replacement.expanded
    assert replacement.blocks[0].for_display(True).render_inputs()[0][0].plain == "full command"


def test_published_details_own_mutable_renderables():
    store = TranscriptStore()
    block_id = store.append(("summary",), {})
    detail = Text("published")
    store.publish_details(block_id, (detail,))
    detail.append(" changed later")
    assert store.blocks[0].for_display(True).render_inputs()[0][0].plain == "published"


def test_animation_does_not_advance_content_revision():
    store = TranscriptStore()
    block_id = store.set_tail("status", ("frame 1",), {})
    revision, content = store.revision, store.content_revision
    store.update(block_id, ("frame 2",), {}, content=False)
    assert store.revision == revision + 1
    assert store.content_revision == content
    store.set_expanded(True)
    assert store.content_revision == content
