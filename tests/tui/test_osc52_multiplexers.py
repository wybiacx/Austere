"""Real multiplexers must deliver one intact OSC 52 request to their outer PTY."""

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

import pytest

from austere.tui.osc52 import build_sequence

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX multiplexer PTY test")


def _require_supported_tmux():
    try:
        result = subprocess.run(["tmux", "-V"], capture_output=True, text=True, check=True, timeout=5)
    except (OSError, subprocess.SubprocessError) as error:
        pytest.fail(f"Cannot check tmux version: {error}", pytrace=False)
    version = result.stdout.strip()
    match = re.fullmatch(r"tmux (?:next-)?(\d+)\.(\d+)[a-z]?", version)
    if match is None:
        pytest.fail(f"Cannot recognize tmux version: {version!r}", pytrace=False)
    if tuple(map(int, match.groups())) < (3, 3):
        pytest.fail(
            f"OSC52 multiplexer tests require tmux >= 3.3; found {version!r}. "
            "Use a supported tmux on PATH and rerun tests/tui/test_osc52_multiplexers.py. "
            "Older versions lack the allow-passthrough option and are not the long-payload test baseline.",
            pytrace=False,
        )


@pytest.mark.parametrize("version", ["tmux 3.3", "tmux 3.3a", "tmux 3.6a", "tmux 4.0", "tmux next-3.6"])
def test_tmux_version_accepts_supported_releases(monkeypatch, version):
    def run(command, **kwargs):
        assert command == ["tmux", "-V"]
        assert kwargs == {"capture_output": True, "text": True, "check": True, "timeout": 5}
        return subprocess.CompletedProcess(command, 0, stdout=version + "\n")

    monkeypatch.setattr(subprocess, "run", run)
    _require_supported_tmux()


@pytest.mark.parametrize("version", ["tmux 2.9a", "tmux 3.2a"])
def test_tmux_version_rejects_old_releases(monkeypatch, version):
    monkeypatch.setattr(
        subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 0, stdout=version)
    )
    with pytest.raises(pytest.fail.Exception, match=r"require tmux >= 3\.3") as error:
        _require_supported_tmux()
    assert version in str(error.value)
    assert "PATH" in str(error.value)


@pytest.mark.parametrize("version", ["", "tmux next", "not tmux 3.3", "tmux 3.3 unknown"])
def test_tmux_version_rejects_unrecognized_output(monkeypatch, version):
    monkeypatch.setattr(
        subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 0, stdout=version)
    )
    with pytest.raises(pytest.fail.Exception, match="Cannot recognize tmux version"):
        _require_supported_tmux()


@pytest.mark.parametrize(
    "error",
    [OSError("unavailable"), subprocess.CalledProcessError(1, ["tmux", "-V"]), subprocess.TimeoutExpired("tmux", 5)],
)
def test_tmux_version_reports_command_errors(monkeypatch, error):
    def run(*args, **kwargs):
        raise error

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(pytest.fail.Exception, match="Cannot check tmux version"):
        _require_supported_tmux()


@pytest.mark.parametrize(
    "route",
    [(), ("tmux",), ("screen",), ("tmux", "tmux"), ("screen", "screen"), ("tmux", "screen"), ("screen", "tmux")],
)
@pytest.mark.parametrize("length", [4, 3000])
def test_real_multiplexer_route(route, length):
    for program in route:
        if not shutil.which(program):
            pytest.skip(f"{program} is not installed")
    if "tmux" in route:
        _require_supported_tmux()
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
        tmux_config.write_text("set -g allow-passthrough on\nset -g status off\n")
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

        def read_until(expected):
            deadline = time.monotonic() + 10
            while expected not in output:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    pytest.fail(f"route={route}: PTY timeout; tail={bytes(output[-1500:])!r}")
                ready, _, _ = select.select([master], [], [], remaining)
                if not ready:
                    continue
                try:
                    data = os.read(master, 65536)
                except OSError:
                    data = b""
                if not data:
                    pytest.fail(f"route={route}: PTY closed; tail={bytes(output[-1500:])!r}")
                output.extend(data)

        try:
            read_until(b"OSC_READY")
            output.clear()
            os.write(master, b"\n")
            expected = build_sequence(text, ()).encode()
            read_until(expected)
            assert output.count(expected) == 1
            assert output.count(b"\x1b]52;c;") == 1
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
