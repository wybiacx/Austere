from __future__ import annotations

import pytest

from austere.core.tools.implementations.shell import posix as bash_server
from austere.core.tools.implementations.shell import sandbox as sandbox_module
from austere.core.tools.implementations.shell.sandbox import (
    SandboxSpec,
)
from tests.helpers.shell_sandbox import (
    _FakeBackend,
    _RecordingBackend,
)


@pytest.fixture(autouse=True)
def reset_bash_server_state(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)
    yield
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)


def test_select_backend_returns_first_available(monkeypatch):
    first = _FakeBackend("first", available=False)
    second = _FakeBackend("second", available=True)
    monkeypatch.setattr(sandbox_module, "_BACKEND_ORDER", (first, second))

    assert sandbox_module.select_backend() is second


def test_select_backend_returns_none_when_all_unavailable(monkeypatch):
    monkeypatch.setattr(sandbox_module, "_BACKEND_ORDER", (_FakeBackend("first", available=False),))

    assert sandbox_module.select_backend() is None


def test_probe_executes_real_wrapped_command(monkeypatch):
    recorded = {}

    class FakeCompleted:
        returncode = 0

    def fake_run(argv, **kwargs):
        recorded["argv"] = argv
        return FakeCompleted()

    monkeypatch.setattr(sandbox_module.subprocess, "run", fake_run)

    backend = _RecordingBackend()
    assert sandbox_module._probe_wrapped_ok(backend) is True
    # The probe must execute the backend's own wrap_command output with the
    # strictest spec, so probe and execution paths can never diverge.
    assert recorded["argv"] == ["bash", "-c", "true"]
    call = backend.calls[0]
    assert call["command"] == "true"
    assert call["spec"] == SandboxSpec()
