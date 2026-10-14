"""Exercise actual PTY input/output, including alternate-screen teardown."""

import os
import re
import select
import signal
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX PTY lifecycle test")


@pytest.mark.parametrize("exit_command,returncode", [("exit", 0), ("crash", 1)])
@pytest.mark.parametrize("remote", [False, True])
def test_one_terminal_owner_through_modal_scroll_resize_and_shutdown(tmp_path, exit_command, returncode, remote):
    import fcntl
    import termios

    master, slave = os.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
    env = dict(os.environ, TERM="xterm-256color", HOME=str(tmp_path))
    for key in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY", "TMUX", "STY", "AUSTERE_OSC52"):
        env.pop(key, None)
    if remote:
        env["SSH_CONNECTION"] = "test"
    process = subprocess.Popen(
        [sys.executable, "-m", "tests.helpers.fullscreen_session"],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        cwd=Path(__file__).resolve().parents[2],
        env=env,
        start_new_session=True,
    )
    os.close(slave)
    output = bytearray()

    def read_until(expected: bytes, *, timeout=10):
        start = len(output)
        deadline = time.monotonic() + timeout
        while expected not in output[start:]:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                pytest.fail(f"PTY did not show {expected!r}; output={bytes(output[-3000:])!r}")
            ready, _, _ = select.select([master], [], [], remaining)
            if not ready:
                continue
            try:
                data = os.read(master, 65536)
            except OSError:
                data = b""
            if not data:
                pytest.fail(f"PTY exited before {expected!r}; output={bytes(output[-3000:])!r}")
            output.extend(data)

    def send(text):
        os.write(master, text.encode())

    try:
        # The first prompt includes interpreter startup and cold imports.
        read_until(b"SESSION_READY", timeout=30)
        send("SHIFT_A\x1b[27;2;13~SHIFT_B\x1b[13;2uSHIFT_C\r")
        read_until(b"SHIFT_ENTER_OK")
        send("/effort\r")
        read_until(b"select reasoning")
        send("4")
        read_until(b"SWITCH_CLEAN_1")
        send("/model\r")
        read_until(b"select model")
        send("2")
        read_until(b"select reasoning")
        fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 18, 60, 0, 0))
        os.kill(process.pid, signal.SIGWINCH)
        send("4")
        read_until(b"confirm model")
        send("1")
        read_until(b"SWITCH_CLEAN_2")
        send("/model\r")
        read_until(b"select model")
        send("\x1b")
        read_until(b"SWITCH_CLEAN_3")
        assert b"model selection canceled" not in output
        assert b"This model's vision capability" not in output
        fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
        os.kill(process.pid, signal.SIGWINCH)
        send("review\r")
        read_until(b"REVIEW_READY")
        send("2")
        read_until(b"REVIEW_RESULT=deny")
        send("review\r")
        read_until(b"REVIEW_READY")
        send("\r")
        read_until(b"REVIEW_RESULT=approve")
        fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 152, 0, 0))
        os.kill(process.pid, signal.SIGWINCH)
        panel_start = len(output)
        send("ansi-panel\r")
        read_until(b"8888888888888888")
        panel_output = bytes(output[panel_start:])
        assert b"PASS" in panel_output and b"RUNNING" in panel_output
        assert re.search(rb"\x1b\[[0-9;]*32m", panel_output)
        send("\x0f")
        read_until(b"details expanded")
        fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
        os.kill(process.pid, signal.SIGWINCH)
        read_until(b"8888888888888888")
        send("\x0f")
        read_until(b"summaries (ctrl+o to expand)")
        send("history\r")
        read_until(b"HISTORY_READY")
        send("\x1b[5~")  # PageUp must not edit or submit the input buffer.
        fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 18, 60, 0, 0))
        os.kill(process.pid, signal.SIGWINCH)
        send("\x1b[1;5F")  # Ctrl+End returns to following the transcript.
        send("stream\r")
        read_until(b"STREAMING_VISIBLE")
        send("tools\r")
        read_until(b"TOOLS_READY")
        assert b"DETAIL_LAST_LINE" not in output
        send("\x0f")  # Ctrl+O expands the actual transcript, not a second terminal app.
        read_until(b"DETAIL_LAST_LINE")
        fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 18, 50, 0, 0))
        os.kill(process.pid, signal.SIGWINCH)
        read_until(b"DETAIL_LAST_LINE")  # Expanded details are re-indexed at the new width.
        send("\x0f")
        # prompt_toolkit preserves the unchanged "tool " prefix on screen.
        read_until(b"summaries (ctrl+o to expand)")
        for index, tool in enumerate(("write_file", "web_fetch", "explore", "background_explore"), 1):
            start = len(output)
            send(f"details-{tool}\r")
            # Every cell changes: the terminal may omit unchanged ready text.
            read_until(str(index).encode() * 16)
            assert b"FORMATTED_DETAIL_LAST" not in output[start:]
            send("\x0f")
            read_until(b"FORMATTED_DETAIL_LAST")
            send("\x0f")
            read_until(b"summaries (ctrl+o to expand)")
        send("copy-ssh\r" if remote else "copy\r")
        read_until(b"COPY_READY")
        send("\x1b[<0;1;1M\x1b[<32;5;1M\x1b[<0;5;1m")
        if remote:
            read_until(b"COPY_CLEAN")
            assert b"\x1b]52;c;Y29weQ==\x07" in output
        else:
            read_until(b"COPY_RESULT='copy'")
        send("/clear\r")
        read_until(b"PTY_HOME_MODEL")
        send("review\r")
        read_until(b"REVIEW_READY")
        send("2")
        read_until(b"REVIEW_RESULT=deny")
        send(exit_command + "\r")
        # Drain while the child shuts down: a full PTY output buffer can block
        # the renderer's final flush, so wait() before reading would deadlock.
        read_until(b"resumed." if exit_command == "exit" else b"controlled PTY failure")
        process.wait(timeout=10)
        while select.select([master], [], [], 0)[0]:
            try:
                data = os.read(master, 65536)
            except OSError:
                break
            if not data:
                break
            output.extend(data)
        assert process.returncode == returncode, bytes(output[-3000:])
        assert output.count(b"\x1b[?1049h") == 1
        assert output.count(b"\x1b[?1049l") == 1
        restored = output.index(b"\x1b[?1049l")
        assert output.count(b"\x1b]52;c;") == (1 if remote else 0)
        assert b"\x1b]52;" not in output[restored:]
        assert b"\x1b[?1000l" in output  # Mouse reporting is disabled on shutdown.
        # VT100 output deduplicates show_cursor(), so the final show may precede
        # leaving the alternate screen. Its final visibility must still be on.
        assert output.rfind(b"\x1b[?25h") > output.rfind(b"\x1b[?25l")
        if exit_command == "exit":
            # Rich wraps this ordinary-text message at the resized terminal width.
            plain_exit = re.sub(rb"\x1b\[[0-?]*[ -/]*[@-~]", b"", output[restored:])
            plain_exit = b" ".join(plain_exit.split())
            assert b"Goodbye. Run pty-run is memory-only and cannot be resumed." in plain_exit
            assert b"HISTORY_READY" not in output[restored:]
        else:
            assert b"controlled PTY failure" in output[restored:]
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        os.close(master)
