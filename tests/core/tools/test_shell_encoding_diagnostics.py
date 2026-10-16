from __future__ import annotations

from pathlib import Path

import pytest

from austere.core.persistence.tool_outputs import ToolOutputStore
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.provider import OutputPersistenceKind, ToolOutputHandling
from austere.core.tools.contracts.result import ToolResult, ToolResultOutput
from austere.core.tools.flow.result_preparer import ToolResultPreparer
from austere.core.tools.implementations.shell import background
from austere.core.tools.implementations.shell.runner import (
    OUTPUT_ENCODING_DATA_KEY,
    OUTPUT_ENCODING_HINT,
    OutputEncodingDiagnostics,
    decode_stream_chunk,
)


@pytest.mark.parametrize(
    ("data", "final", "expected", "consumed", "invalid"),
    [
        (b"x\xe4", False, "x", 1, False),
        (b"x\xe4", True, "x\ufffd", 2, True),
        (b"\xe4\xb8\xad\r", False, "中", 3, False),
        (b"\r\n", False, "\n", 2, False),
        ("\ufffd".encode(), True, "\ufffd", 3, False),
        (b"a\xffb", True, "a\ufffdb", 3, True),
        (b"\xc0\xaf", True, "\ufffd\ufffd", 2, True),
        ("你好".encode("gbk"), True, "你好".encode("gbk").decode("utf8", errors="replace"), 4, True),
    ],
)
def test_encoding_diagnostics_distinguish_invalid_bytes_from_valid_characters(data, final, expected, consumed, invalid):
    diagnostics = OutputEncodingDiagnostics()
    assert decode_stream_chunk(data, flush_partial=final, diagnostics=diagnostics) == (expected, consumed)
    assert diagnostics.invalid_utf8 is invalid
    assert decode_stream_chunk(data, flush_partial=final) == (expected, consumed)


class Proc:
    pid = 123
    returncode = 0

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode


@pytest.fixture
def task_registry(tmp_path):
    log = tmp_path / "output.log"
    log.write_bytes(b"before\xffafter\n")
    registry = background.BackgroundRegistry(terminate=lambda proc: None)
    task = background._BackgroundTask("encoding", "command", Proc(), str(log), str(tmp_path), warn_invalid_utf8=True)
    registry.tasks[task.task_id] = task
    try:
        yield registry, task
    finally:
        registry.tasks.clear()
        background._REGISTRIES.remove(registry)


@pytest.mark.parametrize("preserve", [False, True])
@pytest.mark.parametrize("enabled", [False, True])
def test_background_warning_is_separate_from_raw_log(task_registry, preserve, enabled):
    registry, task = task_registry
    task.warn_invalid_utf8 = enabled
    result = background.read_task_output(registry, task.task_id, preserve_full_output=preserve)
    text = result.text if isinstance(result, ToolResult) else result
    assert (OUTPUT_ENCODING_HINT in text) is enabled
    assert "exited with code 0" in text
    assert task.read_offset == len(Path(task.log_path).read_bytes())
    assert Path(task.log_path).read_bytes() == b"before\xffafter\n"
    if preserve:
        assert result.data["output"] == "before\ufffdafter\n"
        assert result.output.full_text == "before\ufffdafter\n"
        assert result.data.get(OUTPUT_ENCODING_DATA_KEY, False) is enabled
    again = background.read_task_output(registry, task.task_id, preserve_full_output=preserve)
    assert OUTPUT_ENCODING_HINT not in (again.text if isinstance(again, ToolResult) else again)


def test_canceled_background_read_does_not_consume_encoding_error(task_registry, monkeypatch):
    registry, task = task_registry
    monkeypatch.setattr(background, "tool_execution_canceled", lambda: True)
    assert "canceled" in background.read_task_output(registry, task.task_id, preserve_full_output=True)
    assert task.read_offset == 0
    assert not task.exit_notified
    monkeypatch.setattr(background, "tool_execution_canceled", lambda: False)
    commits = []
    monkeypatch.setattr(background, "defer_tool_commit", lambda callback: commits.append(callback) or True)
    result = background.read_task_output(registry, task.task_id, preserve_full_output=True)
    assert OUTPUT_ENCODING_HINT in result.text
    assert task.read_offset == 0
    assert not task.exit_notified
    commits[0]()
    assert task.read_offset == len(Path(task.log_path).read_bytes())
    assert task.exit_notified


def test_preview_warning_does_not_consume_output(task_registry):
    _, task = task_registry
    preview = background.peek_task_output_tail("", task.task_id)
    assert preview.lines[-1] == OUTPUT_ENCODING_HINT
    assert task.read_offset == 0
    assert not task.exit_notified


def test_user_kill_snapshot_includes_encoding_warning(task_registry):
    registry, task = task_registry
    task.proc.returncode = None
    registry._terminate = lambda proc: setattr(proc, "returncode", -1)
    result = background.kill_task_for_user(task.task_id, caller_run_id="encoding-run")
    assert result.status == "killed"
    assert "before\ufffdafter" in result.log_text
    assert result.log_text.count(OUTPUT_ENCODING_HINT) == 1
    assert not Path(task.task_dir).exists()


@pytest.mark.parametrize("kind", [OutputPersistenceKind.FOREGROUND, OutputPersistenceKind.BACKGROUND])
@pytest.mark.parametrize("long_output", [False, True])
def test_encoding_warning_survives_result_projection(tmp_path, kind, long_output):
    command_output = "x" * (60_000 if long_output else 10) + "\ufffd"
    is_background = kind == OutputPersistenceKind.BACKGROUND
    result = ToolResult(
        status="ok",
        text=f"{command_output}\n{OUTPUT_ENCODING_HINT}",
        data={OUTPUT_ENCODING_DATA_KEY: True},
        exit_code=0,
        output=ToolResultOutput(full_text=command_output, background_status="exited with code 0")
        if is_background
        else ToolResultOutput(),
    )
    invocation = ToolInvocation(
        "shell_output" if is_background else "shell",
        {},
        run_id="encoding-run",
        node_id="tools",
        output_handling=ToolOutputHandling(kind),
    )
    context, journal = ToolResultPreparer(ToolOutputStore(tmp_path)).prepare(
        invocation, result, invocation_id="encoding"
    )
    for prepared in (context, journal):
        assert prepared.text.count(OUTPUT_ENCODING_HINT) == 1
        assert prepared.exit_code == 0
    assert journal.data[OUTPUT_ENCODING_DATA_KEY] is True
    if long_output:
        assert context.output.context_truncated
        assert context.data is None
        saved = Path(journal.output.persisted.path).read_text(encoding="utf8")
        assert saved == (command_output if is_background else result.text)
