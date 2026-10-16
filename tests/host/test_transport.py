"""stdio transport: coalescing, watermarks, lost output and line framing (in-process, over os.pipe)."""

from __future__ import annotations

import asyncio
import json
import os
import time

import pytest

from austere.host import transport as transport_module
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


def _tool_output(text: str, sequence: int, omitted_chars: int = 0, stream: str = "stdout") -> dict:
    params = {"session_id": "s", "run_id": "r", "turn_id": "t", "sequence": sequence, "ts": 0.5}
    payload = {"tool_call_id": "c", "step_id": "p", "stream": stream, "text": text, "omitted_chars": omitted_chars}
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
    # Limits above the 20 MB built here keep this about lossless merging.
    transport = StdioTransport(write_fd, soft_limit=64 << 20, hard_limit=128 << 20)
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


def _line(index: int, char: str = "x") -> str:
    return f"{index:04d}" + char * 95 + "\n"


@pytest.mark.parametrize(
    ("text", "limit", "kept"),
    [
        ("x" * 1000, 100, "x" * 100),
        # Multi-byte characters and JSON escapes cost more than one byte each.
        ("中" * 1000, 100, "中" * 33),
        ("a中" * 1000, 100, "a中" * 25),
        ("\x01" * 100, 60, "\x01" * 10),
        ("中" * 100_000, 64 * 1024, "中" * (64 * 1024 // 3)),
        # The tail starts at a line when one begins inside it.
        ("中" * 50 + "\n" + "中" * 20, 100, "中" * 20),
    ],
    ids=["ascii", "cjk", "mixed", "escapes", "cjk-default-tail", "line-aligned"],
)
def test_tail_fills_the_byte_budget(text, limit, kept):
    assert transport_module._tail(text, limit) == kept


def test_output_limits_must_be_ordered():
    for limits in [(100, 100, 1000), (100, 50, 1000), (100, 1000, 1000), (0, 100, 1000)]:
        tail, soft, hard = limits
        with pytest.raises(ValueError):
            StdioTransport(1, soft_limit=soft, hard_limit=hard, tail_bytes=tail)


@pytest.mark.asyncio
@pytest.mark.parametrize("char", ["x", "中"], ids=["ascii", "cjk"])
async def test_trimming_keeps_line_aligned_tails_and_accounts_for_every_character(char):
    read_fd, write_fd = os.pipe()
    transport = StdioTransport(write_fd, soft_limit=4000, hard_limit=1_000_000, tail_bytes=300)
    produced = 0
    for index in range(40):
        transport.send(_tool_output(_line(index, char), index))
        produced += 100
    assert transport.mode == "trimming"
    # The producer's own gap replaces the trimmed text; both are counted.
    transport.send(_tool_output(_line(40, char), 40, omitted_chars=1000))
    produced += 100 + 1000
    for index in range(41, 60):
        transport.send(_tool_output(_line(index, char), index))
        produced += 100
    transport.send(_tool_output("stderr line\n", 60, stream="stderr"))
    expected = transport.pending_bytes
    writer = asyncio.create_task(transport.run_writer())
    await transport.flush()
    writer.cancel()

    data = _read_raw(read_fd)
    os.close(read_fd)
    os.close(write_fd)
    assert len(data) == expected
    assert transport.mode == "normal"
    messages = [json.loads(line)["params"] for line in data.splitlines()]
    stdout = [m for m in messages if m["stream"] == "stdout"]
    assert sum(len(m["text"]) + m["omitted_chars"] for m in stdout) == produced
    assert any(m["omitted_chars"] for m in stdout)
    # Merging trims only past twice the tail, so no entry exceeds that.
    assert all(len(m["text"].encode()) <= 600 and m["text"][0].isdigit() for m in stdout)
    assert [m["text"] for m in messages if m["stream"] == "stderr"] == ["stderr line\n"]


@pytest.mark.asyncio
async def test_modes_leave_only_below_half_the_soft_limit(monkeypatch):
    # One entry per write, so the mode can be observed between writes.
    monkeypatch.setattr("austere.host.transport._BATCH_BYTES", 1)
    read_fd, write_fd = os.pipe()
    transport = StdioTransport(write_fd, soft_limit=4000, hard_limit=1_000_000, tail_bytes=300)
    seen: list[tuple[int, str]] = []
    write_all = transport._write_all

    def record(data: bytes) -> None:
        seen.append((transport.pending_bytes, transport.mode))
        write_all(data)

    transport._write_all = record
    for index in range(4):
        transport.send(event_message("host.note", {"index": index, "pad": "x" * 1050}))
    assert transport.mode == "trimming"
    expected = transport.pending_bytes
    received = bytearray()
    os.set_blocking(read_fd, False)

    async def consume() -> None:
        # Drain while writing: the messages may exceed the OS pipe capacity.
        while len(received) < expected:
            try:
                chunk = os.read(read_fd, 65536)
            except BlockingIOError:
                await asyncio.sleep(0.001)
                continue
            assert chunk, "output pipe closed before all messages arrived"
            received.extend(chunk)

    reader = asyncio.create_task(consume())
    writer = asyncio.create_task(transport.run_writer())
    try:
        async with asyncio.timeout(5):
            await asyncio.gather(transport.flush(), reader)
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
        # Closing the reader also releases an os.write still running in a thread.
        os.close(read_fd)
        writer.cancel()
        await asyncio.gather(writer, return_exceptions=True)
        os.close(write_fd)

    assert len(received) == expected
    messages = [json.loads(line)["params"] for line in received.splitlines()]
    assert messages == [{"index": index, "pad": "x" * 1050} for index in range(4)]
    assert transport.pending_bytes == 0
    # Under the soft limit but above half of it, trimming continues.
    assert [mode for _, mode in seen] == ["trimming", "trimming", "trimming", "normal"]
    assert 2000 < seen[2][0] < 4000


@pytest.mark.asyncio
async def test_resync_drops_only_progress_and_reports_what_it_dropped():
    read_fd, write_fd = os.pipe()
    transport = StdioTransport(write_fd, soft_limit=2000, hard_limit=6000, tail_bytes=200)
    reports: list[dict] = []

    def resync_required(stats: dict) -> None:
        reports.append(stats)
        transport.send(event_message("session.resync_required", {"session_id": "s", **stats}))

    transport.on_resync_required = resync_required
    base = {"session_id": "s", "run_id": "r", "turn_id": "t", "sequence": 1, "ts": 0.5}
    transport.send({"jsonrpc": "2.0", "id": 1, "result": {"turn_id": "t"}})
    transport.send(event_message("turn.started", {**base, "trigger": "message"}))
    progress = 0
    for index in range(80):
        # Alternating streams never merge, so the backlog keeps growing.
        transport.send(_tool_output(_line(index), index, stream="stdout" if index % 2 else "stderr"))
        progress += 1
    assert transport.mode == "resync"
    transport.send(event_message("interaction.requested", {**base, "interaction_id": "i1"}))
    transport.send(event_message("tool.completed", {**base, "step_id": "p"}))
    transport.send(_delta("late", 81))
    progress += 2
    transport.send(event_message("steer.returned", {**base, "texts": ["x"]}))
    transport.send(event_message("turn.finished", {**base, "result": {"answer": "done"}}))
    writer = asyncio.create_task(transport.run_writer())
    await transport.flush()
    assert transport.mode == "normal"
    transport.send(_delta("live again", 90))
    await transport.flush()
    writer.cancel()

    messages = _read_all(read_fd)
    os.close(read_fd)
    os.close(write_fd)
    assert [m.get("method", "response") for m in messages] == [
        "response",
        "turn.started",
        "interaction.requested",
        "steer.returned",
        "turn.finished",
        "session.resync_required",
        "text.delta",
    ]
    [stats] = reports
    assert (stats["dropped_events"], stats["turn_ids"]) == (progress, ["t"])
    assert stats["dropped_bytes"] > 0
    assert messages[-1]["params"]["text"] == "live again"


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
