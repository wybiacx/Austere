from __future__ import annotations

import sys

import pytest

from austere.core.tools.implementations.shell import posix as bash_server
from austere.core.tools.implementations.shell.sandbox import (
    BwrapBackend,
    SeatbeltBackend,
)
from tests.helpers.shell_sandbox import (
    _FakeBackend,
    _RecordingBackend,
    _SymlinkBlindBackend,
    _symlinked_git_workspace,
    _text,
    requires_sandbox,
)


@pytest.fixture(autouse=True)
def reset_bash_server_state(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)
    yield
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)


class _CompletedFakeProc:
    pid = 123
    returncode = 0

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode


class _SymlinkProtectingBackend(_RecordingBackend):
    protects_git_symlink = True


def test_backend_symlink_protection_contract():
    # Seatbelt verified on-host (regex denies unlink/recreate of the link,
    # subpath deny covers content); bwrap structurally cannot protect a
    # symlink inode. Pinning both keeps the facade guard honest.
    assert SeatbeltBackend.protects_git_symlink is True
    assert BwrapBackend.protects_git_symlink is False


def test_bash_refuses_sandbox_on_symlinked_git_without_backend_protection(
    monkeypatch, tmp_path, create_symlink
):
    backend = _SymlinkBlindBackend()
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", backend)
    ws = _symlinked_git_workspace(tmp_path, create_symlink)
    bash_server.configure(mode="sandbox", workspace=[str(ws)])

    result = bash_server.bash("echo should-not-run", "symlink guard test")

    assert "is a symlink" in result
    assert "sandbox=false" in result
    assert backend.calls == []  # refused before any wrap/execution


def test_bash_symlink_guard_also_covers_background(monkeypatch, tmp_path, create_symlink):
    backend = _SymlinkBlindBackend()
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", backend)
    ws = _symlinked_git_workspace(tmp_path, create_symlink)
    bash_server.configure(mode="sandbox", workspace=[str(ws)])

    result = bash_server.bash("echo bg", "symlink guard background test", run_in_background=True)

    assert "is a symlink" in result
    assert "started background task" not in result
    assert backend.calls == []


def test_bash_symlink_guard_fails_closed_for_backend_without_capability(
    monkeypatch, tmp_path, create_symlink
):
    # A backend that never declared the attribute must be treated as unable to
    # protect the link (fail-closed default for future backends).
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", _FakeBackend("mystery", available=True))
    ws = _symlinked_git_workspace(tmp_path, create_symlink)
    bash_server.configure(mode="sandbox", workspace=[str(ws)])

    result = bash_server.bash("echo should-not-run", "symlink guard capability default test")

    assert "is a symlink" in result


def test_bash_runs_on_symlinked_git_with_protecting_backend(monkeypatch, tmp_path, create_symlink):
    backend = _SymlinkProtectingBackend()
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", backend)
    ws = _symlinked_git_workspace(tmp_path, create_symlink)
    bash_server.configure(mode="sandbox", workspace=[str(ws)])
    monkeypatch.setattr(bash_server.subprocess, "Popen", lambda *args, **kwargs: _CompletedFakeProc())

    result = bash_server.bash("echo ok", "symlink protected backend test")

    assert "[exit code: 0]" in result
    assert len(backend.calls) == 1


def test_bash_symlink_guard_ignores_regular_git_dir(monkeypatch, tmp_path):
    backend = _SymlinkBlindBackend()
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", backend)
    ws = tmp_path / "ws"
    (ws / ".git").mkdir(parents=True)
    bash_server.configure(mode="sandbox", workspace=[str(ws)])
    monkeypatch.setattr(bash_server.subprocess, "Popen", lambda *args, **kwargs: _CompletedFakeProc())

    result = bash_server.bash("echo ok", "regular .git no-guard test")

    assert "[exit code: 0]" in result


@requires_sandbox
@pytest.mark.skipif(sys.platform != "darwin", reason="Seatbelt symlink protection is macOS-specific")
def test_sandbox_seatbelt_protects_symlinked_git(tmp_path, create_symlink):
    # The capability Seatbelt opts into: content writes through and around the
    # link are denied, and the link inode itself can be neither removed nor
    # replaced (structural regex).
    ws = _symlinked_git_workspace(tmp_path, create_symlink)
    bash_server.configure(mode="sandbox", workspace=[str(ws)])

    result = bash_server.bash("echo x > .git/hooks/pre-commit", "symlink content write test")
    assert "[exit code: 0]" not in _text(result)
    assert not (ws / "metadata" / "hooks" / "pre-commit").exists()

    result = bash_server.bash("echo x > metadata/hooks/pre-commit", "symlink target write test")
    assert "[exit code: 0]" not in _text(result)

    result = bash_server.bash("rm .git", "symlink unlink test")
    assert "[exit code: 0]" not in _text(result)
    assert (ws / ".git").is_symlink()
