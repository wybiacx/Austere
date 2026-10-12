"""stdio transport: coalescing, watermarks, lost output and line framing (in-process, over os.pipe)."""

from __future__ import annotations

import asyncio
import json
import os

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
