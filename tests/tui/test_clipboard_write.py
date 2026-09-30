import subprocess
from types import SimpleNamespace

import pytest

from austere.tui import clipboard as clip


@pytest.fixture(autouse=True)
def _local_environment(monkeypatch):
    for key in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY", "WAYLAND_DISPLAY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(clip, "_is_wsl", lambda: False)


@pytest.mark.parametrize(
    ("platform", "wayland", "wsl", "executable"),
    [
        ("darwin", False, False, "pbcopy"),
        ("linux", True, False, "wl-copy"),
        ("linux", False, False, "xclip"),
        ("linux", False, True, "powershell.exe"),
        ("win32", False, False, "powershell"),
    ],
)
def test_write_routes_platforms_and_passes_literal_utf8_stdin(monkeypatch, platform, wayland, wsl, executable):
    monkeypatch.setattr(clip.sys, "platform", platform)
    monkeypatch.setattr(clip, "_is_wsl", lambda: wsl)
    if wayland:
        monkeypatch.setenv("WAYLAND_DISPLAY", "test-display")
    calls = []
    monkeypatch.setattr(
        clip.subprocess, "run", lambda args, **kwargs: calls.append((args, kwargs)) or SimpleNamespace(returncode=0)
    )
    text = "中文 'quoted' $variable `literal`\n    indent\n"
    assert clip.write_clipboard(text) == "ok"
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args[0] == executable
    assert text not in " ".join(args)
    assert kwargs["input"] == text.encode("utf-8")
    assert kwargs["stdout"] == subprocess.DEVNULL
    assert kwargs["stderr"] == subprocess.DEVNULL
    assert kwargs["timeout"] == 5.0
    assert "shell" not in kwargs
    if executable.startswith("powershell"):
        assert "-STA" in args
        assert "InputEncoding" in args[-1] and "ReadToEnd()" in args[-1]
        assert "SetText" in args[-1]
    if executable == "pbcopy":
        assert kwargs["env"]["LC_ALL"] == "en_US.UTF-8"


def test_wayland_and_wsl_failures_fall_back_to_x11(monkeypatch):
    monkeypatch.setattr(clip.sys, "platform", "linux")
    monkeypatch.setattr(clip, "_is_wsl", lambda: True)
    monkeypatch.setenv("WAYLAND_DISPLAY", "test-display")
    calls = []

    def run(args, **kwargs):
        calls.append(args[0])
        return SimpleNamespace(returncode=0 if args[0] == "xclip" else 1)

    monkeypatch.setattr(clip.subprocess, "run", run)
    assert clip.write_clipboard("text") == "ok"
    assert calls == ["powershell.exe", "wl-copy", "xclip"]


@pytest.mark.parametrize("error", [FileNotFoundError(), subprocess.TimeoutExpired("clipboard", 5)])
def test_failures_are_reported_without_raising(monkeypatch, error):
    monkeypatch.setattr(clip.sys, "platform", "darwin")

    def run(*args, **kwargs):
        raise error

    monkeypatch.setattr(clip.subprocess, "run", run)
    assert clip.write_clipboard("text") == "unavailable"


def test_empty_unsupported_and_remote_do_not_call_backend(monkeypatch):
    monkeypatch.setattr(clip.subprocess, "run", lambda *args, **kwargs: pytest.fail("unexpected clipboard write"))
    assert clip.write_clipboard("") == "unavailable"
    monkeypatch.setattr(clip.sys, "platform", "unknown")
    assert clip.write_clipboard("text") == "unavailable"
    monkeypatch.setenv("SSH_TTY", "test")
    monkeypatch.setattr(clip.sys, "platform", "darwin")
    assert clip.write_clipboard("text") == "remote"
