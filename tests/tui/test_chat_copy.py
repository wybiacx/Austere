import asyncio
import threading

import pytest

from austere.tui.controls import chat_copy as module
from austere.tui.controls.chat_copy import ChatCopy
from austere.tui.transcript import selection as selection_module
from austere.tui.transcript.copy_map import CopyCancelled
from austere.tui.transcript.model import TranscriptStore
from austere.tui.transcript.selection import Position, SelectedRange


def _range(store, text):
    block = store.append((text,), {})
    return SelectedRange(store.snapshot(), 80, Position(block, 0, 0), Position(block, 0, len(text)))


@pytest.mark.asyncio
async def test_copy_writes_in_order_without_blocking_loop(monkeypatch):
    store = TranscriptStore()
    calls, notes = [], []
    started = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()

    def write(text):
        if text == "first":
            loop.call_soon_threadsafe(started.set)
            assert release.wait(2)
        calls.append(text)
        return "ok"

    monkeypatch.setattr(module, "write_clipboard", write)
    copier = ChatCopy(store, lambda *args: notes.append(args), lambda: None)
    try:
        copier.submit(_range(store, "first"))
        copier.submit(_range(store, "second"))
        await asyncio.wait_for(started.wait(), 2)
        assert calls == []
        release.set()
        await asyncio.wait_for(copier._worker, 2)
        assert calls == ["first", "second"]
        assert copier.hint == "copied"
        assert notes == []
    finally:
        release.set()
        await copier.close()
    assert copier._timer is None


@pytest.mark.asyncio
async def test_close_drains_started_write_but_discards_pending_copy(monkeypatch):
    store = TranscriptStore()
    started, release = asyncio.Event(), threading.Event()
    calls = []
    loop = asyncio.get_running_loop()

    def write(text):
        loop.call_soon_threadsafe(started.set)
        assert release.wait(2)
        calls.append(text)
        return "ok"

    monkeypatch.setattr(module, "write_clipboard", write)
    copier = ChatCopy(store, lambda *args: pytest.fail("late notification"), lambda: None)
    copier.submit(_range(store, "first"))
    copier.submit(_range(store, "second"))
    try:
        await asyncio.wait_for(started.wait(), 2)
        closing = asyncio.create_task(copier.close())
        await asyncio.sleep(0)
        assert not closing.done()
        release.set()
        await asyncio.wait_for(closing, 2)
        assert calls == ["first"]
        assert copier.hint == ""
        assert copier._worker is None
    finally:
        release.set()
        await copier.close()


@pytest.mark.asyncio
async def test_close_cancels_unfinished_text_extraction(monkeypatch):
    store = TranscriptStore()
    started = asyncio.Event()
    never = asyncio.Event()

    class SlowRange:
        def __init__(self):
            self.store = store.snapshot()

        async def text(self):
            started.set()
            await never.wait()
            return "unused"

    monkeypatch.setattr(module, "write_clipboard", lambda text: pytest.fail("late write"))
    copier = ChatCopy(store, lambda *args: None, lambda: None)
    copier.submit(SlowRange())
    await asyncio.wait_for(started.wait(), 2)
    await asyncio.wait_for(copier.close(), 2)
    assert copier._worker is None


@pytest.mark.asyncio
async def test_close_joins_real_range_renderer_without_late_clipboard_write(monkeypatch):
    entered = asyncio.Event()
    finished = threading.Event()
    loop = asyncio.get_running_loop()

    def render(block, width, *, cancel):
        loop.call_soon_threadsafe(entered.set)
        try:
            assert cancel.wait(2)
            raise CopyCancelled
        finally:
            finished.set()

    monkeypatch.setattr(selection_module, "render_copy_layout", render)
    monkeypatch.setattr(module, "write_clipboard", lambda text: pytest.fail("late clipboard write"))
    store = TranscriptStore()
    copier = ChatCopy(store, lambda *args: pytest.fail("late notification"), lambda: None)
    copier.submit(_range(store, "cancel this extraction"))
    await asyncio.wait_for(entered.wait(), 2)
    await asyncio.wait_for(copier.close(), 2)
    assert finished.is_set()
    assert copier._worker is None


@pytest.mark.asyncio
async def test_history_change_during_real_extraction_discards_result(monkeypatch):
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    original = selection_module.render_copy_layout

    def render(*args, **kwargs):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(2)
        return original(*args, **kwargs)

    monkeypatch.setattr(selection_module, "render_copy_layout", render)
    monkeypatch.setattr(module, "write_clipboard", lambda text: pytest.fail("stale clipboard write"))
    store = TranscriptStore()
    copier = ChatCopy(store, lambda *args: pytest.fail("stale notification"), lambda: None)
    copier.submit(_range(store, "obsolete"))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        store.clear()
        release.set()
        await asyncio.wait_for(copier._worker, 2)
    finally:
        release.set()
        await copier.close()


@pytest.mark.asyncio
async def test_copy_can_restart_after_closing_before_worker_starts(monkeypatch):
    store = TranscriptStore()
    written = []
    monkeypatch.setattr(module, "write_clipboard", lambda text: written.append(text) or "ok")
    copier = ChatCopy(store, lambda *args: None, lambda: None)
    copier.submit(_range(store, "cancelled"))
    await copier.close()
    copier.open()
    copier.submit(_range(store, "next"))
    await copier._worker
    await copier.close()
    assert written == ["next"]


@pytest.mark.asyncio
async def test_history_replacement_discards_queued_selection(monkeypatch):
    store = TranscriptStore()
    monkeypatch.setattr(module, "write_clipboard", lambda text: pytest.fail("stale clipboard write"))
    copier = ChatCopy(store, lambda *args: None, lambda: None)
    copier.submit(_range(store, "obsolete"))
    store.clear()
    await copier._worker
    await copier.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("result", ["unavailable", "remote"])
async def test_failure_has_feedback_but_no_success_hint(monkeypatch, result):
    store = TranscriptStore()
    notes = []
    monkeypatch.setattr(module, "write_clipboard", lambda text: result)
    copier = ChatCopy(store, lambda *args: notes.append(args), lambda: None)
    copier.submit(_range(store, "secret selection"))
    await copier._worker
    assert len(notes) == 1 and notes[0][1] is True
    assert "secret selection" not in notes[0][0]
    assert copier.hint == ""
    await copier.close()
