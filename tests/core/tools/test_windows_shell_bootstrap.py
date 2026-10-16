from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from austere.core.tools.implementations.shell import windows, windows_bootstrap


@pytest.mark.parametrize("code", [0, 1, 7, 0xC0000005])
def test_bootstrap_preserves_argv_handles_and_exit_code(monkeypatch, tmp_path, code):
    argv = ["shell.exe", "-Command", "param($x='a'); Write-Output $x # " + "q" * 25_000]
    payload = tmp_path / "command.json"
    payload.write_text(json.dumps(argv), encoding="utf-8")
    calls = []
    monkeypatch.setattr(windows_bootstrap, "_configure_console", lambda: calls.append("console"))

    class Proc:
        def wait(self):
            return code

    def popen(actual, **kwargs):
        assert calls == ["console"]
        assert not payload.exists()
        assert actual == argv
        assert kwargs == {"stdin": subprocess.DEVNULL, "shell": False}
        return Proc()

    monkeypatch.setattr(windows_bootstrap.subprocess, "Popen", popen)
    assert windows_bootstrap.main([str(payload)]) == code


@pytest.mark.parametrize("failure", ["payload", "console", "spawn"])
def test_bootstrap_fails_closed_without_echoing_command(monkeypatch, tmp_path, failure):
    payload = tmp_path / "command.json"
    payload.write_text('"private-command"' if failure == "payload" else '["private-command"]', encoding="utf-8")
    messages = []
    monkeypatch.setattr(windows_bootstrap.os, "write", lambda fd, data: messages.append((fd, data)))

    def configure():
        if failure == "console":
            raise OSError("private-command")

    def popen(*args, **kwargs):
        assert failure == "spawn", "must not execute before successful initialization"
        raise FileNotFoundError("private-command")

    monkeypatch.setattr(windows_bootstrap, "_configure_console", configure)
    monkeypatch.setattr(windows_bootstrap.subprocess, "Popen", popen)
    assert windows_bootstrap.main([str(payload)]) == 125
    assert not payload.exists()
    [(fd, message)] = messages
    assert fd == 2
    assert b"[shell bootstrap error]" in message
    assert b"private-command" not in message


@pytest.mark.parametrize("minimal", [False, True])
def test_launch_is_isolated_and_overrides_only_child_io_encoding(monkeypatch, tmp_path, minimal):
    windows.configure(mode="host", workspace=[str(tmp_path)], minimal_env=minimal)
    monkeypatch.setenv("PYTHONIOENCODING", "cp936")
    monkeypatch.setenv("PYTHONUTF8", "0")
    monkeypatch.setattr(windows, "_command_argv", lambda command: ["cmd.exe", "/c", command])
    argv, env, extra = windows._prepare_launch("echo original", str(tmp_path), str(tmp_path))
    assert argv[:3] == [sys.executable, "-I", "-S"]
    assert argv[-2].endswith("windows_bootstrap.py")
    assert json.loads((tmp_path / "command.json").read_text()) == ["cmd.exe", "/c", "echo original"]
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert os.environ["PYTHONIOENCODING"] == "cp936"
    assert os.environ["PYTHONUTF8"] == "0"
    if not minimal:
        assert env["PYTHONUTF8"] == "0"
    assert extra["shell"] is False
    if sys.platform == "win32":
        assert extra["creationflags"] == subprocess.CREATE_NEW_CONSOLE
        assert extra["startupinfo"].wShowWindow == subprocess.SW_HIDE
        assert extra["startupinfo"].dwFlags & subprocess.STARTF_USESHOWWINDOW
