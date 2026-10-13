"""Real-subprocess contract: readiness, session open/close, stdin EOF, stdout purity, framing errors."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from austere.host import protocol
from tests.helpers.host_process import REPO_ROOT, TIMEOUT, HostProcess


def _reason(error: dict) -> str:
    assert error["code"] == protocol.ERROR_CODES[error["data"]["reason"]]
    return error["data"]["reason"]


def test_ready_open_state_and_close(tmp_path):
    with HostProcess(tmp_path) as host:
        assert host.ready["protocol_version"] == protocol.PROTOCOL_VERSION
        assert protocol.validate(host.ready, protocol.HostReadyEvent) == []
        assert {"session.open", "session.close", "session.get_state"} <= set(host.ready["capabilities"]["methods"])

        opened = host.open(protocol_version=1)
        assert protocol.validate(opened, protocol.SessionOpenResult) == []
        assert (opened["session"], opened["recovery"]) == (None, None)
        state = host.call("session.get_state")
        assert (state["session_id"], state["state"], state["auto_wake"]) == ("sess-1", "idle", True)
        assert state["provider"] == "deepseek"
        assert state["output_mode"] == "normal" and state["output_backlog_bytes"] >= 0

        closed = host.call("session.close")
        assert closed == {"saved": True, "save_error": None, "close_error": None}
        assert host.wait_exit() == 0
        assert all(json.loads(line) for line in host.raw_lines)


def test_session_guards(tmp_path):
    with HostProcess(tmp_path) as host:
        assert _reason(host.call_error("session.get_state")) == "session_not_open"
        error = host.call_error("session.open", {"config": host.config(), "protocol_version": 2})
        assert _reason(error) == "unsupported_protocol_version"
        assert error["data"]["supported"] == [1]
        assert _reason(host.call_error("session.get_state")) == "session_not_open"

        host.open()
        assert _reason(host.call_error("session.open", {"config": host.config()})) == "session_already_open"
        error = host.call_error("session.get_state", {"session_id": "other"})
        assert _reason(error) == "session_mismatch"
        assert _reason(host.call_error("session.get_state", session=False)) == "invalid_params"
        host.call("session.close")
        assert host.wait_exit() == 0


def test_open_failures_leave_the_host_usable(tmp_path):
    with HostProcess(tmp_path) as host:
        missing = tmp_path / "missing-settings.json"
        error = host.call_error("session.open", {"config": host.config(settings_file=str(missing))})
        assert _reason(error) == "configuration_error"
        assert _reason(host.call_error("session.open", {"config": host.config(home=" ")})) == "configuration_error"
        assert _reason(host.call_error("session.open", {"config": host.config(max_steps=0)})) == "configuration_error"
        error = host.call_error("session.open", {"config": host.config(run_store="memory"), "run_id": "nope"})
        assert _reason(error) == "run_not_found"
        error = host.call_error("session.open", {"config": {"workspace": str(tmp_path)}})
        assert _reason(error) == "invalid_params"

        assert host.open()["state"]["state"] == "idle"
        host.call("session.close")
        assert host.wait_exit() == 0


def test_stdout_carries_only_protocol_data(tmp_path):
    with HostProcess(tmp_path, script={"noise_on_create": True}) as host:
        host.open()
        host.call("session.close")
        assert host.wait_exit() == 0
        assert all(json.loads(line)["jsonrpc"] == "2.0" for line in host.raw_lines)
        stderr = host.stderr_text()
        assert "noise from print()" in stderr and "noise from fd 1" in stderr


def test_framing_errors_are_reported_and_the_host_keeps_serving(tmp_path):
    with HostProcess(tmp_path) as host:
        host.send_raw(b"{not json\n\n")
        assert _reason(host.response(None)["error"]) == "parse_error"
        host.send_raw(b'{"jsonrpc": "2.0", "method": "session.get_state"}\n')
        assert _reason(host.response(None)["error"]) == "invalid_request"
        host.send_raw(b'{"jsonrpc": "2.0", "id": 99, "method": "session.teleport"}\n')
        assert _reason(host.response(99)["error"]) == "method_not_found"

        host.send_raw(b"x" * (protocol.MAX_MESSAGE_BYTES + 10) + b"\n")
        error = host.response(None)["error"]
        assert _reason(error) == "message_too_large"
        assert error["data"]["limit"] == protocol.MAX_MESSAGE_BYTES

        assert host.open()["state"]["state"] == "idle"
        host.call("session.close")
        assert host.wait_exit() == 0


@pytest.mark.parametrize(
    "limits",
    [
        ("--output-tail-kib", "100", "--output-soft-limit-kib", "50"),
        ("--output-soft-limit-kib", "2048", "--output-hard-limit-kib", "1024"),
        ("--output-tail-kib", "0"),
    ],
)
def test_misordered_output_limits_exit_with_code_2(limits):
    completed = subprocess.run(
        [sys.executable, "-m", "austere.host", *limits],
        cwd=REPO_ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=TIMEOUT,
    )
    assert completed.returncode == 2
    assert completed.stdout == b""
    assert b"output limits must satisfy" in completed.stderr


def test_stdin_eof_before_open_exits_cleanly(tmp_path):
    with HostProcess(tmp_path) as host:
        host.close_stdin()
        assert host.wait_exit() == 0


def test_stdin_eof_while_idle_closes_the_session(tmp_path):
    with HostProcess(tmp_path) as host:
        host.open()
        host.close_stdin()
        assert host.wait_exit() == 0
        assert "session closed" in host.stderr_text()
