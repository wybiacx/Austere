from __future__ import annotations

import os
import re
import sys
import time

import pytest

from austere.core.tools.implementations.shell import posix as bash_server
from tests.helpers.shell_sandbox import (
    _RecordingBackend,
)


@pytest.fixture(autouse=True)
def reset_bash_server_state(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)
    yield
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)


def test_sandbox_spec_none_without_backend(monkeypatch, tmp_path):
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", None)
    assert bash_server._sandbox_spec(True, (str(tmp_path),)) is None


def test_sandbox_spec_none_in_host_mode(monkeypatch, tmp_path):
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", _RecordingBackend())
    assert bash_server._sandbox_spec(False, (str(tmp_path),)) is None


def test_sandbox_spec_realpaths_roots_when_sandboxed(monkeypatch, tmp_path):
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", _RecordingBackend())
    spec = bash_server._sandbox_spec(True, (str(tmp_path),))
    assert spec is not None
    assert spec.writable_roots == (os.path.realpath(str(tmp_path)),)


def test_sandbox_preexec_invokes_backend_with_spec(monkeypatch, tmp_path):
    # The preexec seam must actually reach the backend, or a preexec-type
    # backend (e.g. Landlock) would be selected but apply no isolation.
    backend = _RecordingBackend()
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", backend)
    spec = bash_server._sandbox_spec(True, (str(tmp_path),))

    bash_server._sandbox_preexec(spec)

    assert backend.preexec_specs == [spec]


def test_sandbox_preexec_noop_without_spec(monkeypatch):
    backend = _RecordingBackend()
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", backend)

    bash_server._sandbox_preexec(None)  # host mode / no backend — must not raise

    assert backend.preexec_specs == []


def test_bash_sandbox_mode_wraps_with_workspace_and_runtime_roots(monkeypatch, tmp_path):
    captured = {}

    class FakeProc:
        pid = 123
        returncode = 0

        def wait(self, timeout=None):
            return 0

    backend = _RecordingBackend()
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", backend)
    bash_server.configure(mode="sandbox", workspace=[str(tmp_path)])

    def fake_popen(*args, **kwargs):
        captured.update(kwargs)
        return FakeProc()

    monkeypatch.setattr(bash_server.subprocess, "Popen", fake_popen)

    result = bash_server.bash("echo ok", "sandbox wrap smoke test")

    assert "[exit code: 0]" in result
    assert captured["cwd"] == str(tmp_path)
    assert len(backend.calls) == 1
    call = backend.calls[0]
    assert call["command"] == "echo ok"
    roots = call["spec"].writable_roots
    assert roots[0] == os.path.realpath(str(tmp_path))
    assert len(roots) == 2  # workspace + per-call runtime dir
    assert call["roots_exist"] == (True, True)
    # Git protection targets the workspace roots only — never the runtime dir,
    # whose redirected cache legitimately holds git clones from build tools.
    assert call["spec"].git_protected_roots == (os.path.realpath(str(tmp_path)),)
    assert call["spec"].readonly_subpaths == ()  # no repo in this workspace


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_bash_sandbox_background_wraps_after_task_dir_exists(monkeypatch, tmp_path):
    backend = _RecordingBackend()
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", backend)
    bash_server.configure(mode="sandbox", workspace=[str(tmp_path)])

    started = bash_server.bash("echo bg-ok", "sandbox background wrap test", run_in_background=True)

    assert "started background task" in started
    match = re.search(r"started background task '([0-9a-f]+)'", started)
    assert match is not None
    task_id = match.group(1)
    try:
        assert len(backend.calls) == 1
        call = backend.calls[0]
        roots = call["spec"].writable_roots
        assert roots[0] == os.path.realpath(str(tmp_path))
        assert len(roots) == 2  # workspace + task dir
        assert call["roots_exist"] == (True, True)
        assert call["spec"].git_protected_roots == (os.path.realpath(str(tmp_path)),)
        task = bash_server._background_tasks[task_id]
        assert os.path.realpath(task.task_dir) == roots[1]
    finally:
        for _ in range(50):
            if "killed" in bash_server.bash_kill(task_id) or task_id not in bash_server._background_tasks:
                break
            time.sleep(0.1)


def test_apply_config_does_not_leave_half_configured_sandbox_state(monkeypatch, tmp_path):
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", None)
    state = bash_server._ExecutionState(mode="host", workspace=[str(tmp_path)])

    with pytest.raises(RuntimeError):
        bash_server._apply_config(state, mode="sandbox", workspace=[str(tmp_path)])

    # Failed validation must not mutate state into an unusable sandbox mode.
    assert state.mode == "host"


def test_bash_refuses_sandbox_without_backend_even_if_state_inconsistent(monkeypatch, tmp_path):
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", None)
    # Force an inconsistent state directly, bypassing _apply_config's guard.
    state = bash_server._ExecutionState(mode="sandbox", workspace=[str(tmp_path)])

    def guarded_bash():
        return bash_server.bash("echo should-not-run", "fail-closed backstop check")

    token = bash_server._state_var.set(state)
    try:
        result = guarded_bash()
    finally:
        bash_server._state_var.reset(token)

    assert "requires an OS sandbox backend" in result


def test_bash_reports_missing_workspace_configuration():
    state = bash_server._ExecutionState()

    def unconfigured_bash():
        return bash_server.bash("echo ok", "unconfigured state check")

    token = bash_server._state_var.set(state)
    try:
        result = unconfigured_bash()
    finally:
        bash_server._state_var.reset(token)

    assert result == "Error: execution tools are not configured with a workspace"
