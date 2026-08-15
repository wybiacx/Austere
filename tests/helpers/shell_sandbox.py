from __future__ import annotations

import os

import pytest

from austere.core.tools.implementations.shell.sandbox import (
    SandboxSpec,
    select_backend,
)


class _FakeBackend:
    def __init__(self, name: str, available: bool) -> None:
        self.name = name
        self._available = available

    def available(self) -> bool:
        return self._available

    def wrap_command(self, command: str, spec: SandboxSpec) -> str:
        return command

    def preexec(self, spec: SandboxSpec) -> None:
        return None


class _RecordingBackend:
    name = "recording"

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.preexec_specs: list[SandboxSpec] = []

    def available(self) -> bool:
        return True

    def wrap_command(self, command: str, spec: SandboxSpec) -> str:
        self.calls.append(
            {
                "command": command,
                "spec": spec,
                # Captured at wrap time: every writable root must already exist.
                "roots_exist": tuple(os.path.isdir(root) for root in spec.writable_roots),
            }
        )
        return command

    def preexec(self, spec: SandboxSpec) -> None:
        self.preexec_specs.append(spec)


_BACKEND = select_backend()


requires_sandbox = pytest.mark.skipif(_BACKEND is None, reason="no OS sandbox backend available on this host")


def _text(result) -> str:
    # bash returns a ToolResult (instead of a plain string) when a sandboxed
    # failure matches the write-denial signatures; normalize for assertions.
    return result if isinstance(result, str) else result.text


class _SymlinkBlindBackend(_RecordingBackend):
    protects_git_symlink = False


def _symlinked_git_workspace(tmp_path, create_symlink):
    ws = tmp_path / "ws"
    (ws / "metadata" / "hooks").mkdir(parents=True)
    create_symlink(ws / ".git", "metadata", target_is_directory=True)
    return ws
