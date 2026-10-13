from __future__ import annotations

import json
import subprocess
import sys
import threading
import time

import pytest

from austere.core.tools.implementations.shell import background
from austere.core.tools.implementations.shell import posix as bash_server
from austere.core.tools.implementations.shell.runner import (  # noqa: E402
    _read_new_output,
    decode_stream_chunk,
)
from tests.helpers.bash_server import _background_task_id


@pytest.fixture(autouse=True)
def reset_bash_server_state(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)
    yield
    # The exit listener is a process-global slot; a leaked one would receive
    # exits from later tests' tasks.
    background.set_task_exit_listener(None)


def test_bash_server_format_output_caps_long_output():
    stdout = "x" * 60_000

    output = bash_server._format_output(stdout, "warning", "[exit code: 0]")

    assert len(output) < len(stdout)
    assert output.startswith("x" * bash_server._MAX_OUTPUT_CHARS)
    assert output.endswith(f"[truncated to {bash_server._MAX_OUTPUT_CHARS} chars]")


def test_decode_stream_chunk_holds_back_an_incomplete_character():
    # "中" is e4 b8 ad; a reader that lands between the writes must not decode
    # the lead byte on its own — text-mode reads do, and the character is then
    # corrupt for good.
    text, consumed = decode_stream_chunk(b"hi \xe4", flush_partial=False)
    assert text == "hi "
    assert consumed == 3

    text, consumed = decode_stream_chunk(b"\xe4\xb8\xad", flush_partial=False)
    assert text == "中"
    assert consumed == 3


def test_decode_stream_chunk_flushes_a_tail_that_will_never_complete():
    text, consumed = decode_stream_chunk(b"x\xe4", flush_partial=True)
    assert text == "x\ufffd"
    assert consumed == 2
    # Nothing to hold back in complete or empty input.
    assert decode_stream_chunk(b"plain", flush_partial=False) == ("plain", 5)
    assert decode_stream_chunk(b"", flush_partial=False) == ("", 0)


def test_decode_stream_chunk_normalizes_line_endings():
    # Same translation the readers used to get from text mode: the TUI's live
    # window normalizes as well, and a bare \r overwrites the line in a
    # committed block.
    assert decode_stream_chunk(b"a\rb\r\nc\n", flush_partial=True) == ("a\nb\nc\n", 7)


def test_decode_stream_chunk_holds_back_a_trailing_carriage_return():
    # Translating the \r now would turn a CRLF split across two reads into two
    # newlines.
    text, consumed = decode_stream_chunk(b"x\r", flush_partial=False)
    assert text == "x"
    assert consumed == 1

    text, consumed = decode_stream_chunk(b"\r\ny", flush_partial=False)
    assert text == "\ny"
    assert consumed == 3

    # A lone \r resolves to one newline once the next byte says it is not a CRLF.
    assert decode_stream_chunk(b"\rb", flush_partial=False) == ("\nb", 2)
    # With the writer gone the held-back \r is a newline of its own.
    assert decode_stream_chunk(b"a\r", flush_partial=True) == ("a\n", 2)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash foreground test")
def test_foreground_output_normalizes_carriage_returns(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])

    result = bash_server.bash(r"printf 'a\rb\r\nc\n'", "emit carriage returns")

    assert "\r" not in result
    assert "a\nb\nc" in result


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_background_output_normalizes_carriage_returns(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    started = bash_server.bash("sleep 30", "start a background process", run_in_background=True)
    task_id = _background_task_id(started)
    task = bash_server._background_tasks[task_id]

    try:
        with open(task.log_path, "ab") as writer:
            writer.write(b"step 1\rstep 2\r\n")
        output = bash_server.bash_output(task_id)
        assert "\r" not in output
        assert "step 1\nstep 2" in output
    finally:
        bash_server.bash_kill(task_id)


def test_foreground_incremental_read_survives_a_split_character(tmp_path):
    path = tmp_path / "stdout.txt"
    with open(path, "w+", encoding="utf-8", errors="replace") as stream_file:
        with open(path, "ab") as writer:
            writer.write(b"\xe4")
        chunk, offset = _read_new_output(stream_file, 0)
        assert chunk == ""
        assert offset == 0

        with open(path, "ab") as writer:
            writer.write(b"\xb8\xad\n")
        chunk, offset = _read_new_output(stream_file, offset)
        assert chunk == "中\n"
        assert offset == 4


def test_foreground_incremental_reads_do_not_move_the_writers_offset(tmp_path):
    # The child writes through a descriptor that shares the runner's file
    # offset. Seeking it for a read moved the child's write position back, so
    # its next write overwrote earlier output; a busy interpreter widens the
    # gap between the seek and the read until most runs lose data.
    lines = 300
    child = (
        "import sys, time\n"
        f"for _ in range({lines}):\n"
        "    sys.stdout.write('x' * 499 + '\\n'); sys.stdout.flush(); time.sleep(0.002)\n"
    )
    stop = threading.Event()

    def contend() -> None:
        blob = {"text": "y" * 200_000}
        while not stop.is_set():
            json.dumps(blob)

    contender = threading.Thread(target=contend, daemon=True)
    contender.start()
    path = tmp_path / "stdout.txt"
    streamed = []
    try:
        with open(path, "w+", encoding="utf-8", errors="replace") as stream_file:
            proc = subprocess.Popen([sys.executable, "-c", child], stdout=stream_file)
            offset = 0
            while proc.poll() is None:
                chunk, offset = _read_new_output(stream_file, offset)
                streamed.append(chunk)
                time.sleep(0.001)
            chunk, offset = _read_new_output(stream_file, offset, flush_partial=True)
            streamed.append(chunk)
    finally:
        stop.set()
        contender.join()

    assert path.stat().st_size == lines * 500
    assert "".join(streamed) == ("x" * 499 + "\n") * lines


class _ExitAfterReadProc:
    """Reports running until the read is done, then exits — writing a last line.

    Reproduces the narrow window where a task finishes between the read and the
    status check: whichever poll decides the status must also be the one the
    read was completed against.
    """

    pid = 4242

    def __init__(self, log_path: str) -> None:
        self.log_path = log_path
        self.polls = 0

    def poll(self):
        self.polls += 1
        if self.polls == 2:
            # Between the read and the status: the child flushes its tail and dies.
            with open(self.log_path, "ab") as handle:
                handle.write(b"final line\n")
            return None
        if self.polls >= 3:
            return 0
        return None


def test_read_reporting_an_exit_never_leaves_the_tail_unread(tmp_path):
    log_path = tmp_path / "output.log"
    log_path.write_bytes(b"first part\n")
    registry = background.BackgroundRegistry(terminate=lambda proc: None)
    task = background._BackgroundTask(
        task_id="t1",
        command="demo",
        proc=_ExitAfterReadProc(str(log_path)),
        log_path=str(log_path),
        task_dir=str(tmp_path),
    )
    registry.tasks["t1"] = task

    result = background.read_task_output(registry, "t1", preserve_full_output=False, wait_seconds=0)

    # Reporting the exit while the tail is still unread would strand it: the
    # suppressed notification leaves the model no reason to read again.
    if "exited with code 0" in result:
        assert "final line" in result
        assert task.read_offset == len(log_path.read_bytes())
    else:
        assert task.exit_notified is False
        assert "t1" in [entry.task_id for entry in background.pending_exit_notifications("")]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_background_read_survives_a_character_split_across_writes(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    started = bash_server.bash("sleep 30", "start a background process", run_in_background=True)
    task_id = _background_task_id(started)
    task = bash_server._background_tasks[task_id]

    try:
        with open(task.log_path, "ab") as writer:
            writer.write(b"progress \xe4")
        first = bash_server.bash_output(task_id)
        # The lead byte is held back instead of becoming a replacement char
        # (the formatter rstrips, so match without the trailing space).
        assert "progress" in first
        assert "\ufffd" not in first

        with open(task.log_path, "ab") as writer:
            writer.write(b"\xb8\xad\n")
        second = bash_server.bash_output(task_id)
        assert "中" in second
        assert "\ufffd" not in second
    finally:
        bash_server.bash_kill(task_id)
