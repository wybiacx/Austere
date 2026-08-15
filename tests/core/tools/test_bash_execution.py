from __future__ import annotations

import shlex
import subprocess
import sys

import pytest

from austere.core.tools.flow.execution_context import (
    ToolExecutionContext,
    emit_tool_output_delta,
    reset_tool_execution_context,
    set_tool_execution_context,
)
from austere.core.tools.implementations.shell import background
from austere.core.tools.implementations.shell import posix as bash_server


@pytest.fixture(autouse=True)
def reset_bash_server_state(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)
    yield
    # The exit listener is a process-global slot; a leaked one would receive
    # exits from later tests' tasks.
    background.set_task_exit_listener(None)


@pytest.mark.skipif(sys.platform == "win32", reason="preexec_fn not supported on Windows")
def test_bash_server_streams_foreground_output_delta():
    events = []
    token = set_tool_execution_context(
        ToolExecutionContext(
            run_id="run_stream",
            step_id="step_1",
            node_id="tools",
            invocation_id="invocation_1",
            checkpoint_id="",
            stream_sink=events.append,
        )
    )
    try:
        script = "import time; print('one', flush=True); time.sleep(0.1); print('two', flush=True)"
        output = bash_server.bash(
            f"{shlex.quote(sys.executable)} -c {shlex.quote(script)}",
            explanation="test streaming output",
            timeout=5,
        )
    finally:
        reset_tool_execution_context(token)

    assert "one" in output
    assert "two" in output
    assert "[exit code: 0]" in output
    assert any(event["stream"] == "stdout" and "one" in event["text"] for event in events)


def test_emit_tool_output_delta_ignores_stream_sink_failure():
    token = set_tool_execution_context(
        ToolExecutionContext(
            run_id="run_stream",
            step_id="step_1",
            node_id="tools",
            invocation_id="invocation_1",
            checkpoint_id="",
            stream_sink=lambda _event: (_ for _ in ()).throw(RuntimeError("callback failure")),
        )
    )
    try:
        emit_tool_output_delta("stdout", "one\n")
    finally:
        reset_tool_execution_context(token)


@pytest.mark.skipif(sys.platform == "win32", reason="preexec_fn not supported on Windows")
def test_bash_server_ignores_stream_sink_failure():
    token = set_tool_execution_context(
        ToolExecutionContext(
            run_id="run_stream",
            step_id="step_1",
            node_id="tools",
            invocation_id="invocation_1",
            checkpoint_id="",
            stream_sink=lambda _event: (_ for _ in ()).throw(RuntimeError("callback failure")),
        )
    )
    try:
        script = "print('one', flush=True)"
        output = bash_server.bash(
            f"{shlex.quote(sys.executable)} -c {shlex.quote(script)}",
            explanation="test streaming output",
            timeout=5,
        )
    finally:
        reset_tool_execution_context(token)

    assert "one" in output
    assert "[exit code: 0]" in output
    assert "callback failure" not in output


def test_bash_toolset_sandbox_mode_requires_backend(monkeypatch, tmp_path):
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", None)

    with pytest.raises(RuntimeError) as excinfo:
        bash_server.configure(mode="sandbox", workspace=[str(tmp_path)])

    assert "sandbox" in str(excinfo.value)
    assert "backend" in str(excinfo.value)


def test_bash_toolset_sandbox_mode_requires_workspace():
    with pytest.raises(ValueError) as excinfo:
        bash_server.configure(mode="sandbox")

    assert "workspace" in str(excinfo.value)


def test_bash_server_closes_child_stdin(monkeypatch, tmp_path):
    captured = {}

    class FakeProc:
        pid = 123
        returncode = 0

        def wait(self, timeout=None):
            return 0

    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    monkeypatch.setattr(bash_server, "_check_blocked", lambda command: None)
    monkeypatch.setattr(bash_server, "_check_rm_targets", lambda command, roots: None)

    def fake_popen(*args, **kwargs):
        captured.update(kwargs)
        return FakeProc()

    monkeypatch.setattr(bash_server.subprocess, "Popen", fake_popen)

    result = bash_server.bash("echo ok", "smoke test")

    assert "[exit code: 0]" in result
    assert captured["stdin"] is subprocess.DEVNULL


def test_bash_server_host_runtime_dir_is_cleaned(monkeypatch, tmp_path):
    captured = {}
    workspace = tmp_path / "workspace"
    runtime_dir = tmp_path / "runtime"
    workspace.mkdir()

    class FakeProc:
        pid = 123
        returncode = 0

        def wait(self, timeout=None):
            return 0

    bash_server.configure(mode="host", workspace=[str(workspace)])
    monkeypatch.setattr(bash_server, "_check_blocked", lambda command: None)
    monkeypatch.setattr(bash_server, "_check_rm_targets", lambda command, roots: None)
    monkeypatch.setattr(bash_server.tempfile, "mkdtemp", lambda prefix: str(runtime_dir))

    def fake_popen(*args, **kwargs):
        captured.update(kwargs)
        return FakeProc()

    monkeypatch.setattr(bash_server.subprocess, "Popen", fake_popen)

    result = bash_server.bash("echo ok", "smoke test")

    assert "[exit code: 0]" in result
    assert captured["cwd"] == str(workspace)
    assert captured["env"]["TMPDIR"] == str(runtime_dir / "tmp")
    assert captured["env"]["HOME"] != str(runtime_dir / "home")
    assert not runtime_dir.exists()


def test_bash_server_timeout_does_not_wait_forever_when_termination_fails(monkeypatch, tmp_path):
    class FakeProc:
        pid = 123
        returncode = None

        def poll(self):
            return None

        def kill(self):
            return None

        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired(["bash"], timeout)

    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    monkeypatch.setattr(bash_server, "_check_blocked", lambda command: None)
    monkeypatch.setattr(bash_server, "_check_rm_targets", lambda command, roots: None)
    monkeypatch.setattr(bash_server.subprocess, "Popen", lambda *args, **kwargs: FakeProc())

    result = bash_server.bash("long running", "verify timeout handling", timeout=1)

    assert result == "[timed out after 1s; process could not be terminated]"


@pytest.mark.skipif(sys.platform == "win32", reason="preexec_fn not supported on Windows")
def test_bash_server_background_command_returns_without_waiting_for_child(monkeypatch, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    bash_server.configure(mode="host", workspace=[str(workspace)])
    monkeypatch.setattr(bash_server, "_check_blocked", lambda command: None)
    monkeypatch.setattr(bash_server, "_check_rm_targets", lambda command, roots: None)

    result = bash_server.bash(
        "sleep 5 & echo started",
        "verify background process does not hold output capture open",
        timeout=1,
    )

    assert "started" in result
    assert "[exit code: 0]" in result


def test_bash_server_rejects_blank_explanation():
    assert bash_server.bash("echo ok", "") == "Error: explanation is required and must be non-empty"
    assert bash_server.bash("echo ok", "   ") == "Error: explanation is required and must be non-empty"
