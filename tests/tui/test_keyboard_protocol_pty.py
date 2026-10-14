"""PTY simulation of a terminal's replies; this is NOT a physical key test."""

import json
import os
import select
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

from austere.tui.controls.input_terminal import POP, PUSH, QUERY

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX PTY protocol integration")


@pytest.mark.parametrize("support", ["supported", "existing_flags", "unsupported", "silent", "unconfirmed"])
@pytest.mark.parametrize("ending", ["/quit", "/crash"])
def test_query_key_dispatch_and_restore_over_pty(tmp_path, support, ending):
    import fcntl
    import termios

    master, slave = os.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 120, 0, 0))
    report_path = tmp_path / "report.json"
    env = dict(os.environ, TERM="xterm-256color")
    process = subprocess.Popen(
        [sys.executable, "-m", "tests.playground.keyboard_probe", "--output", str(report_path)],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        cwd=Path(__file__).resolve().parents[2],
        env=env,
        start_new_session=True,
    )
    os.close(slave)
    output = bytearray()
    replies = 0

    def pump():
        nonlocal replies
        if select.select([master], [], [], 0.02)[0]:
            try:
                output.extend(os.read(master, 65536))
            except OSError:
                return
        while output.count(QUERY.encode()) > replies:
            replies += 1
            if support == "silent" or (support == "unconfirmed" and replies > 1):
                continue
            if support == "unsupported":
                os.write(master, b"\x1b[?62;4c")
                continue
            flags = 31 if support == "existing_flags" else 0
            reply = f"\x1b[?{flags if replies == 1 else 1}u\x1b[?62;4c".encode()
            # Deliberately split responses on a byte boundary.
            os.write(master, reply[:4])
            os.write(master, reply[4:])

    def until(predicate, *, timeout=5):
        deadline = time.monotonic() + timeout
        while not predicate():
            assert time.monotonic() < deadline, bytes(output[-2000:])
            pump()

    try:
        # The first prompt includes interpreter startup and cold imports.
        until(lambda: b"Type A," in output, timeout=30)
        if support in ("supported", "existing_flags"):
            until(lambda: replies == 2)
        else:
            deadline = time.monotonic() + 0.3
            while time.monotonic() < deadline:
                pump()
        os.write(master, b"A\x1b[13;2uB\x1b[106;5uC\r")
        until(lambda: b"77777777" in output)
        os.write(master, ending.encode() + b"\r")
        until(lambda: process.poll() is not None)
        report = json.loads(report_path.read_text())
        assert report["submissions"] == ["A\nB\nC", ending]
        assert report["exit"] == ("normal" if ending == "/quit" else "RuntimeError")
        assert output.count(b"\x1b[?1049h") == 1
        assert output.count(b"\x1b[?1049l") == 1
        if support in ("supported", "existing_flags", "unconfirmed"):
            assert report["keyboard_output"] == [QUERY, PUSH + QUERY, POP]
            assert output.index(b"\x1b[?1049h") < output.index(QUERY.encode())
            assert output.index(PUSH.encode()) < output.index(POP.encode()) < output.index(b"\x1b[?1049l")
        else:
            assert report["keyboard_output"] == [QUERY]
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
        os.close(master)
