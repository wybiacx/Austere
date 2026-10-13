"""Real-subprocess contract: a frontend that stops reading degrades live output, never the turn."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

from austere.host import protocol
from tests.helpers.host_process import HostProcess

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash output test")

# Writes `total` ASCII characters per stream in 100-character lines, `batch`
# characters per flushed write with `pause` seconds between writes, to stdout
# or to stdout and stderr alternately, then creates `marker`.
_GENERATOR = """\
import sys, time
total, batch, pause, streams, marker = int(sys.argv[1]), int(sys.argv[2]), float(sys.argv[3]), sys.argv[4], sys.argv[5]
targets = [sys.stdout] if streams == "stdout" else [sys.stdout, sys.stderr]
line = "x" * 99 + "\\n"
written = 0
while written < total:
    size = min(batch, total - written)
    for target in targets:
        target.write((line * (size // 100 + 1))[:size])
        target.flush()
    written += size
    time.sleep(pause)
open(marker, "w").close()
"""


def _bash_turn(tmp_path: Path, total: int, batch: int, streams: str) -> list[dict]:
    script = tmp_path / "generate.py"
    script.write_text(_GENERATOR, encoding="utf-8")
    args = [sys.executable, str(script), str(total), str(batch), "0.02", streams, str(tmp_path / "written")]
    command = " ".join(f'"{part}"' for part in args)
    tool = {"name": "bash", "args": {"command": command, "explanation": "flood", "timeout": 120}}
    return [{"tools": [tool]}, {"text": "ran it"}]


def _limits(soft: int, hard: int, tail: int) -> tuple[str, ...]:
    return ("--output-soft-limit-kib", str(soft), "--output-hard-limit-kib", str(hard), "--output-tail-kib", str(tail))


def _run_unread(host: HostProcess) -> None:
    """Start a turn and let it finish while nothing reads the host's stdout."""
    host.pause_reading()
    host.request("turn.start", {"text": "flood"})
    deadline = time.monotonic() + 60
    # The model's second call means the tool finished and the agent went on.
    while len(host.llm_calls()) < 2:
        assert time.monotonic() < deadline, host.stderr_text()
        time.sleep(0.05)
    time.sleep(0.5)
    host.resume_reading()


def _accounted(outputs: list[dict], stream: str) -> int:
    return sum(len(event["text"]) + event["omitted_chars"] for event in outputs if event["stream"] == stream)


@posix_only
def test_an_unread_frontend_gets_trimmed_output_and_the_turn_completes(tmp_path):
    total = 5_000_000
    responses = _bash_turn(tmp_path, total, batch=50_000, streams="stdout")
    with HostProcess(tmp_path, responses, args=_limits(soft=256, hard=65536, tail=16)) as host:
        host.open({"approval": "auto"})
        _run_unread(host)
        finished = host.next_event("turn.finished", timeout=60)

        result = finished["result"]
        assert (result["status"], result["finish_reason"], result["answer"]) == ("completed", "final_answer", "ran it")
        outputs = host.events("tool.output")
        assert any(event["omitted_chars"] > 0 for event in outputs)
        assert _accounted(outputs, "stdout") == total
        assert host.events("session.resync_required") == []
        assert "trimming live output" in host.stderr_text()
        state = host.call("session.get_state")
        assert (state["output_mode"], state["output_backlog_bytes"] < 128 * 1024) == ("normal", True)


@posix_only
def test_a_backlog_past_the_hard_limit_drops_progress_until_resync(tmp_path):
    responses = _bash_turn(tmp_path, 1_500_000, batch=20_000, streams="both")
    with HostProcess(tmp_path, responses, args=_limits(soft=64, hard=256, tail=8)) as host:
        host.open({"approval": "auto"})
        _run_unread(host)
        resync = host.next_event("session.resync_required", timeout=60)
        finished = host.next_event("turn.finished", timeout=60)

        assert protocol.validate(resync, protocol.SessionResyncRequiredEvent) == []
        assert resync["session_id"] == "sess-1"
        assert resync["dropped_events"] > 0 and resync["dropped_bytes"] > 0
        assert finished["turn_id"] in resync["turn_ids"]
        result = finished["result"]
        assert (result["status"], result["finish_reason"], result["answer"]) == ("completed", "final_answer", "ran it")
        [call] = result["tool_calls"]
        assert call["name"] == "bash" and call["status"] == "ok"
        assert "passed the hard limit" in host.stderr_text()
        assert host.call("session.get_state")["output_mode"] == "normal"
