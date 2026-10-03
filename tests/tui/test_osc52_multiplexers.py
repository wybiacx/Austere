"""Real multiplexers must deliver one intact OSC 52 request to their outer PTY."""

import errno
import os
import re
import select
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from austere.tui.osc52 import build_sequence

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX multiplexer PTY test")


def _tmux_version():
    try:
        result = subprocess.run(["tmux", "-V"], capture_output=True, text=True, check=True, timeout=5)
    except (OSError, subprocess.SubprocessError) as error:
        pytest.fail(f"Cannot check tmux version: {error}", pytrace=False)
    return result.stdout.strip()


def _tmux_config(version):
    match = re.fullmatch(r"tmux (?:next-)?(\d+)\.(\d+)[a-z]?", version)
    if match is None:
        pytest.fail(f"Cannot recognize tmux version: {version!r}", pytrace=False)
    config = "set -g status off\n"
    if tuple(map(int, match.groups())) >= (3, 3):
        config += "set -g allow-passthrough on\n"
    return config


def test_tmux_version_reads_installed_binary(monkeypatch):
    def run(command, **kwargs):
        assert command == ["tmux", "-V"]
        assert kwargs == {"capture_output": True, "text": True, "check": True, "timeout": 5}
        return subprocess.CompletedProcess(command, 0, stdout="tmux 3.2a\n")

    monkeypatch.setattr(subprocess, "run", run)
    assert _tmux_version() == "tmux 3.2a"


@pytest.mark.parametrize(
    ("version", "passthrough_option"),
    [
        ("tmux 2.9a", False),
        ("tmux 3.2a", False),
        ("tmux 3.3", True),
        ("tmux 3.3a", True),
        ("tmux 3.5a", True),
        ("tmux 4.0", True),
        ("tmux next-3.6", True),
    ],
)
def test_tmux_config_matches_version(version, passthrough_option):
    expected = "set -g status off\n"
    if passthrough_option:
        expected += "set -g allow-passthrough on\n"
    assert _tmux_config(version) == expected


@pytest.mark.parametrize("version", ["", "tmux next", "not tmux 3.3", "tmux 3.3 unknown"])
def test_tmux_config_rejects_unrecognized_version(version):
    with pytest.raises(pytest.fail.Exception, match="Cannot recognize tmux version"):
        _tmux_config(version)


@pytest.mark.parametrize(
    "error",
    [OSError("unavailable"), subprocess.CalledProcessError(1, ["tmux", "-V"]), subprocess.TimeoutExpired("tmux", 5)],
)
def test_tmux_version_reports_command_errors(monkeypatch, error):
    def run(*args, **kwargs):
        raise error

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(pytest.fail.Exception, match="Cannot check tmux version"):
        _tmux_version()


def _read_until(master, expected, output, *, phase, context, process):
    def fail(reason):
        pytest.fail(
            f"{context}; phase={phase}; {reason}; process_exit={process.poll()}; "
            f"expected_bytes={len(expected)}; received_bytes={len(output)}; "
            f"head={bytes(output[:128])!r}; tail={bytes(output[-128:])!r}",
            pytrace=False,
        )

    deadline = time.monotonic() + 10
    while expected not in output:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            fail("PTY timeout")
        ready, _, _ = select.select([master], [], [], remaining)
        if not ready:
            continue
        try:
            data = os.read(master, 65536)
        except OSError as error:
            if error.errno == errno.EIO:
                fail("PTY closed (EIO)")
            fail(f"PTY read error: {error}")
        if not data:
            fail("PTY closed (EOF)")
        output.extend(data)


def test_pty_read_accumulates_fragmented_output(monkeypatch):
    chunks = iter([b"prefix", b"OSC_", b"READYsuffix"])
    monkeypatch.setattr(select, "select", lambda *args: ([10], [], []))
    monkeypatch.setattr(os, "read", lambda *args: next(chunks))
    output = bytearray()
    _read_until(10, b"OSC_READY", output, phase="ready", context="route=()", process=SimpleNamespace(poll=lambda: None))
    assert output == b"prefixOSC_READYsuffix"


def test_pty_read_does_not_consume_more_after_expected_output(monkeypatch):
    def unexpected_read(*args):
        pytest.fail("output is already complete")

    monkeypatch.setattr(select, "select", unexpected_read)
    output = bytearray(b"OSC_READY")
    _read_until(10, b"OSC_READY", output, phase="ready", context="route=()", process=SimpleNamespace(poll=lambda: None))
    assert output == b"OSC_READY"


def test_pty_timeout_reports_bounded_phase_context(monkeypatch):
    clock = iter([0, 11])
    monkeypatch.setattr(time, "monotonic", lambda: next(clock))
    with pytest.raises(pytest.fail.Exception) as error:
        _read_until(
            10,
            b"expected",
            bytearray(b"x" * 4096),
            phase="payload",
            context="route=('tmux',); version=tmux 3.2a",
            process=SimpleNamespace(poll=lambda: None),
        )
    message = str(error.value)
    assert "phase=payload; PTY timeout" in message
    assert "version=tmux 3.2a" in message
    assert "expected_bytes=8; received_bytes=4096" in message
    assert "process_exit=None" in message
    assert len(message) < 600


@pytest.mark.parametrize("read_errno", [None, errno.EIO, errno.EBADF])
def test_pty_read_failure_distinguishes_eof_and_errors(monkeypatch, read_errno):
    monkeypatch.setattr(select, "select", lambda *args: ([10], [], []))

    def read(*args):
        if read_errno is not None:
            raise OSError(read_errno, os.strerror(read_errno))
        return b""

    monkeypatch.setattr(os, "read", read)
    reason = "PTY read error" if read_errno == errno.EBADF else "PTY closed"
    with pytest.raises(pytest.fail.Exception, match=reason) as error:
        _read_until(
            10, b"OSC_READY", bytearray(), phase="ready", context="route=()", process=SimpleNamespace(poll=lambda: 1)
        )
    assert "phase=ready" in str(error.value) and "process_exit=1" in str(error.value)


@pytest.mark.parametrize(
    "route",
    [(), ("tmux",), ("screen",), ("tmux", "tmux"), ("screen", "screen"), ("tmux", "screen"), ("screen", "tmux")],
)
@pytest.mark.parametrize("length", [4, 3000])
def test_real_multiplexer_route(route, length):
    for program in route:
        if not shutil.which(program):
            pytest.skip(f"{program} is not installed")
    tmux_version = _tmux_version() if "tmux" in route else None
    tmux_config_text = _tmux_config(tmux_version) if tmux_version is not None else ""
    import fcntl
    import termios

    # Unix-domain socket paths have a small platform-specific length limit.
    with tempfile.TemporaryDirectory(prefix="osc52-", dir="/tmp") as directory:
        root = Path(directory)
        text = "copy" if length == 4 else "中文\n  indented\n" * length
        sequence = build_sequence(text, route)
        sequence_path = root / "sequence"
        sequence_path.write_text(sequence)
        tmux_config = root / "tmux.conf"
        tmux_config.write_text(tmux_config_text)
        screen_config = root / "screenrc"
        screen_config.write_text("startup_message off\n")
        screen_dir = root / "screen"
        screen_dir.mkdir(mode=0o700)
        env = dict(os.environ, TERM="xterm-256color", SCREENDIR=str(screen_dir))
        for key in ("TMUX", "STY"):
            env.pop(key, None)
        command = [
            sys.executable,
            "-c",
            "import pathlib,sys; print('OSC_READY', flush=True); input(); "
            "sys.stdout.write(pathlib.Path(sys.argv[1]).read_text()); sys.stdout.flush(); input()",
            str(sequence_path),
        ]
        sockets = []
        for index, layer in enumerate(route):
            # Old macOS screen synthesizes names longer than its own TERM limit.
            # An inner receiver uses the common screen terminal capabilities.
            terminal = "screen" if index + 1 < len(route) else "xterm-256color"
            launch = ["env", "-u", "TMUX", "-u", "STY", f"TERM={terminal}"]
            if layer == "tmux":
                socket = root / f"tmux-{index}"
                sockets.append(socket)
                command = [
                    *launch,
                    "tmux",
                    "-S",
                    str(socket),
                    "-f",
                    str(tmux_config),
                    "new-session",
                    *command,
                ]
            else:
                command = [
                    *launch,
                    "screen",
                    "-m",
                    "-c",
                    str(screen_config),
                    "-T",
                    "screen",
                    "-S",
                    f"osc52-{index}",
                    *command,
                ]
        master, slave = os.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
        process = subprocess.Popen(command, stdin=slave, stdout=slave, stderr=slave, env=env, start_new_session=True)
        os.close(slave)
        output = bytearray()

        context = (
            f"route={route}; version={tmux_version}; text_bytes={len(text.encode())}; "
            f"wrapped_bytes={len(sequence.encode())}"
        )

        def read_until(expected, phase):
            _read_until(master, expected, output, phase=phase, context=context, process=process)

        try:
            read_until(b"OSC_READY", "ready")
            output.clear()
            os.write(master, b"\n")
            expected = build_sequence(text, ()).encode()
            read_until(expected, "payload")
            assert output.count(expected) == 1, f"{context}; phase=content"
            assert output.count(b"\x1b]52;c;") == 1, f"{context}; phase=content"
            os.write(master, b"\n")
        finally:
            for socket in sockets:
                subprocess.run(
                    ["tmux", "-S", str(socket), "kill-server"],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                )
            for session in screen_dir.iterdir():
                subprocess.run(
                    ["screen", "-S", session.name, "-X", "quit"],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                )
            # Drain teardown output before waiting: screen can block on its PTY.
            deadline = time.monotonic() + 5
            while process.poll() is None and time.monotonic() < deadline:
                if select.select([master], [], [], 0.1)[0]:
                    try:
                        if not os.read(master, 65536):
                            break
                    except OSError:
                        break
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            os.close(master)
