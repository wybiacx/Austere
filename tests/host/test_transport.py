"""stdio transport: coalescing, watermarks, lost output and line framing (in-process, over os.pipe)."""

from __future__ import annotations

import asyncio
import json
import os
import time

import pytest

from austere.host.dispatch import event_message
from austere.host.transport import StdioTransport


def _delta(text: str, sequence: int, message_id: str = "m1") -> dict:
    params = {"session_id": "s", "run_id": "r", "turn_id": "t", "sequence": sequence, "ts": 0.0}
    return event_message("text.delta", {**params, "message_id": message_id, "text": text, "attempt": 1})


def _read_all(fd: int) -> list[dict]:
    os.set_blocking(fd, False)
    data = b""
    while True:
        try:
            chunk = os.read(fd, 65536)
        except BlockingIOError:
            break
        if not chunk:
            break
        data += chunk
    return [json.loads(line) for line in data.splitlines()]


@pytest.mark.asyncio
async def test_adjacent_deltas_merge_without_losing_text_or_order():
    read_fd, write_fd = os.pipe()
    transport = StdioTransport(write_fd)
    transport.send(_delta("Hel", 1))
    transport.send(_delta("lo", 2))
    transport.send(_delta("x", 3, message_id="m2"))
    transport.send(event_message("tool.started", {"step": 1}))
    transport.send(_delta(" again", 4, message_id="m2"))
    writer = asyncio.create_task(transport.run_writer())
    await transport.flush()
    writer.cancel()

    messages = _read_all(read_fd)
    os.close(read_fd)
    os.close(write_fd)
    assert [(m["method"], m["params"].get("text")) for m in messages] == [
        ("text.delta", "Hello"),
        ("text.delta", "x"),
        ("tool.started", None),
        ("text.delta", " again"),
    ]
    assert messages[0]["params"]["sequence"] == 2
    assert transport.pending_bytes == 0


def _tool_output(text: str, sequence: int, omitted_chars: int = 0) -> dict:
    params = {"session_id": "s", "run_id": "r", "turn_id": "t", "sequence": sequence, "ts": 0.5}
    payload = {"tool_call_id": "c", "step_id": "p", "stream": "stdout", "text": text, "omitted_chars": omitted_chars}
    return event_message("tool.output", {**params, **payload})


def _read_raw(fd: int) -> bytes:
    os.set_blocking(fd, False)
    data = b""
    while True:
        try:
            chunk = os.read(fd, 1 << 20)
        except BlockingIOError:
            return data
        if not chunk:
            return data
        data += chunk


@pytest.mark.asyncio
async def test_pending_bytes_are_exactly_the_bytes_written():
    read_fd, write_fd = os.pipe()
    transport = StdioTransport(write_fd)
    # Escapes, multi-byte characters and growing sequence digits all change
    # the encoded size; the count must follow each of them.
    transport.send(_delta('say "hi"\n', 9))
    transport.send(_delta("中文\t\x01 é", 10))
    transport.send(_delta("🙂\\", 100000))
    transport.send(event_message("tool.started", {"name": "bash", "note": '引号"'}))
    transport.send(_tool_output("a\r\n", 1))
    transport.send(_tool_output("b", 2))
    expected = transport.pending_bytes
    writer = asyncio.create_task(transport.run_writer())
    await transport.flush()
    writer.cancel()

    data = _read_raw(read_fd)
    os.close(read_fd)
    os.close(write_fd)
    assert len(data) == expected
    assert transport.pending_bytes == 0
    messages = [json.loads(line) for line in data.splitlines()]
    assert messages[0]["params"]["text"] == 'say "hi"\n中文\t\x01 é🙂\\'
    assert messages[0]["params"]["sequence"] == 100000
    assert messages[2]["params"]["text"] == "a\r\nb"


@pytest.mark.asyncio
async def test_a_delta_with_an_earlier_gap_is_not_merged_into_its_predecessor():
    read_fd, write_fd = os.pipe()
    transport = StdioTransport(write_fd)
    transport.send(_tool_output("head\n", 1))
    transport.send(_tool_output("tail\n", 2, omitted_chars=500))
    transport.send(_tool_output("more\n", 3))
    writer = asyncio.create_task(transport.run_writer())
    await transport.flush()
    writer.cancel()

    messages = _read_all(read_fd)
    os.close(read_fd)
    os.close(write_fd)
    assert [(m["params"]["text"], m["params"]["omitted_chars"]) for m in messages] == [
        ("head\n", 0),
        ("tail\nmore\n", 500),
    ]


@pytest.mark.asyncio
async def test_merging_a_long_run_of_deltas_is_linear():
    read_fd, write_fd = os.pipe()
    transport = StdioTransport(write_fd)
    piece = "x" * 1023 + "\n"
    started = time.monotonic()
    for sequence in range(20_000):
        transport.send(_delta(piece, sequence))
    elapsed = time.monotonic() - started
    expected = transport.pending_bytes

    reader = asyncio.create_task(asyncio.to_thread(_read_until_closed, read_fd))
    writer = asyncio.create_task(transport.run_writer())
    await transport.flush()
    writer.cancel()
    os.close(write_fd)
    data = await reader
    os.close(read_fd)

    # Re-copying the merged text on every delta would move ~200 GB here.
    assert elapsed < 10
    assert len(data) == expected
    [message] = [json.loads(line) for line in data.splitlines()]
    assert message["params"]["text"] == piece * 20_000


def _read_until_closed(fd: int) -> bytes:
    chunks = []
    while chunk := os.read(fd, 1 << 20):
        chunks.append(chunk)
    return b"".join(chunks)


@pytest.mark.asyncio
async def test_watermarks_signal_backpressure_once_and_drain():
    read_fd, write_fd = os.pipe()
    transport = StdioTransport(write_fd, high_water=1000, low_water=100)
    signals: list[str] = []
    transport.on_backpressure = lambda: signals.append("high")
    transport.on_drained = lambda: signals.append("drained")

    for index in range(20):
        transport.send(event_message("tool.started", {"index": index, "pad": "x" * 100}))
    assert signals == ["high"]
    writer = asyncio.create_task(transport.run_writer())
    await transport.flush()
    writer.cancel()

    assert len(_read_all(read_fd)) == 20
    assert signals == ["high", "drained"]
    os.close(read_fd)
    os.close(write_fd)


@pytest.mark.asyncio
async def test_closed_output_reports_loss_and_drops_later_sends():
    read_fd, write_fd = os.pipe()
    os.close(read_fd)
    transport = StdioTransport(write_fd)
    lost = asyncio.Event()
    transport.on_lost = lost.set
    transport.send(event_message("host.ready", {}))
    writer = asyncio.create_task(transport.run_writer())
    await asyncio.wait_for(lost.wait(), timeout=5)
    await writer

    assert transport.lost
    transport.send(event_message("host.ready", {}))
    await transport.flush()
    os.close(write_fd)


@pytest.mark.asyncio
async def test_reader_splits_lines_skips_blanks_and_rejects_oversized_messages():
    in_read, in_write = os.pipe()
    out_read, out_write = os.pipe()
    transport = StdioTransport(out_write, in_read, max_message_bytes=16)
    lines: list[bytes] = []
    events: list[str] = []
    eof = asyncio.Event()

    def on_eof() -> None:
        events.append("eof")
        eof.set()

    transport.start_reader(lines.append, lambda: events.append("too_large"), on_eof)
    os.write(in_write, b'{"a":1}\n\n   \n' + b"y" * 40 + b"\n" + b'{"b":2}\n{"tail":3}')
    os.close(in_write)
    await asyncio.wait_for(eof.wait(), timeout=5)

    assert lines == [b'{"a":1}', b'{"b":2}', b'{"tail":3}']
    assert events == ["too_large", "eof"]
    for fd in (in_read, out_read, out_write):
        os.close(fd)
