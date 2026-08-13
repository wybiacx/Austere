from __future__ import annotations

import asyncio
import shlex
import shutil
import sys
import threading
import time

import pytest

from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.flow.execution_context import (
    ToolExecutionContext,
    reset_tool_execution_context,
    set_tool_execution_context,
)
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.implementations.shell import background
from austere.core.tools.implementations.shell import posix as bash_server
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.bash_server import _background_task_id, _run_context_token, _start_background_task_as


@pytest.fixture(autouse=True)
def reset_bash_server_state(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)
    yield
    # The exit listener is a process-global slot; a leaked one would receive
    # exits from later tests' tasks.
    background.set_task_exit_listener(None)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_bash_output_wait_returns_as_soon_as_the_task_exits(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    started = bash_server.bash(
        "sleep 0.3; echo wait-done",
        "start a short background process",
        run_in_background=True,
    )
    task_id = _background_task_id(started)

    try:
        began = time.monotonic()
        output = bash_server.bash_output(task_id, wait=60)
        elapsed = time.monotonic() - began

        assert "wait-done" in output
        assert "exited with code 0" in output
        # Returned on the exit, not after the full wait budget.
        assert elapsed < 30
        # The wait saw the exit, so the completion reminder must not repeat it.
        assert task_id not in [entry.task_id for entry in background.pending_exit_notifications("")]
    finally:
        bash_server.bash_kill(task_id)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_bash_output_wait_times_out_with_the_task_still_running(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    started = bash_server.bash(
        "echo first-line; sleep 30",
        "start a long background process",
        run_in_background=True,
    )
    task_id = _background_task_id(started)

    try:
        output = bash_server.bash_output(task_id, wait=1)

        assert "first-line" in output
        # "waited and it is still going" must be distinguishable from a plain snapshot.
        assert "running (wait timed out after 1s)" in output
        assert bash_server._background_tasks[task_id].exit_notified is False
    finally:
        bash_server.bash_kill(task_id)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_bash_output_wait_is_capped(monkeypatch, tmp_path):
    # The wait cannot be cancelled mid-flight, so the cap is what bounds a
    # user stop's worst-case latency.
    monkeypatch.setattr(background, "MAX_WAIT_SECONDS", 1)
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    started = bash_server.bash("sleep 30", "start a long background process", run_in_background=True)
    task_id = _background_task_id(started)

    try:
        began = time.monotonic()
        output = bash_server.bash_output(task_id, wait=600)
        elapsed = time.monotonic() - began

        assert "running (wait timed out after 1s)" in output
        assert elapsed < 30
    finally:
        bash_server.bash_kill(task_id)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_bash_output_wait_never_blocks_on_unknown_or_foreign_tasks(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    task_id = _start_background_task_as("run-a")
    expected_error = f"Error: background task '{task_id}' belongs to another run."

    try:
        began = time.monotonic()
        assert bash_server.bash_output("does-not-exist", wait=600) == "Error: unknown background task 'does-not-exist'"
        token = _run_context_token("run-b")
        try:
            assert bash_server.bash_output(task_id, wait=600) == expected_error
        finally:
            reset_tool_execution_context(token)
        # Existence and ownership are settled before the wait: neither call held the turn.
        assert time.monotonic() - began < 30
    finally:
        token = _run_context_token("run-a")
        try:
            bash_server.bash_kill(task_id)
        finally:
            reset_tool_execution_context(token)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_bash_output_wait_streams_output_live(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    code = "import time; print('chunk-1'); time.sleep(0.5); print('chunk-2')"
    started = bash_server.bash(
        f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}",
        "verify the blocking wait streams output live",
        run_in_background=True,
    )
    task_id = _background_task_id(started)
    deltas: list[tuple[str, str]] = []
    token = set_tool_execution_context(
        ToolExecutionContext(
            run_id="",
            step_id="step",
            node_id="tools",
            invocation_id="inv",
            checkpoint_id="",
            stream_sink=lambda payload: deltas.append((payload["stream"], payload["text"])),
        )
    )
    try:
        output = bash_server.bash_output(task_id, wait=60)
    finally:
        reset_tool_execution_context(token)
        bash_server.bash_kill(task_id)

    assert "chunk-1" in output
    assert "chunk-2" in output
    # The stream is a live surface; the returned observation still carries the
    # output exactly once.
    assert output.count("chunk-1") == 1
    streamed = "".join(text for _, text in deltas)
    assert "chunk-1" in streamed
    assert {stream for stream, _ in deltas} == {"combined"}


def _canceled_context_token(canceled: threading.Event):
    return set_tool_execution_context(
        ToolExecutionContext(
            run_id="",
            step_id="step",
            node_id="tools",
            invocation_id="inv",
            checkpoint_id="",
            cancel_event=canceled,
        )
    )


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_canceled_read_consumes_neither_output_nor_the_exit_notice(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    started = bash_server.bash("echo canceled-read", "start a short background process", run_in_background=True)
    task_id = _background_task_id(started)
    task = bash_server._background_tasks[task_id]
    for _ in range(100):
        if task.proc.poll() is not None:
            break
        time.sleep(0.1)
    assert task.proc.poll() is not None

    canceled = threading.Event()
    canceled.set()
    token = _canceled_context_token(canceled)
    try:
        result = bash_server.bash_output(task_id, wait=60)
    finally:
        reset_tool_execution_context(token)

    # The stopped call's result is discarded, so the read must leave no trace:
    # the output stays readable and the exit still owes a notification.
    assert "canceled" in result
    assert task.read_offset == 0
    assert task.exit_notified is False
    assert task_id in [entry.task_id for entry in background.pending_exit_notifications("")]

    try:
        output = bash_server.bash_output(task_id)
        assert "canceled-read" in output
        assert "exited with code 0" in output
    finally:
        bash_server.bash_kill(task_id)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_wait_ends_early_when_the_awaiting_caller_is_canceled(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    started = bash_server.bash(
        "echo before-cancel; sleep 30",
        "start a long background process",
        run_in_background=True,
    )
    task_id = _background_task_id(started)
    task = bash_server._background_tasks[task_id]

    canceled = threading.Event()
    token = _canceled_context_token(canceled)
    timer = threading.Timer(0.5, canceled.set)
    timer.start()
    try:
        began = time.monotonic()
        result = bash_server.bash_output(task_id, wait=600)
        elapsed = time.monotonic() - began
    finally:
        timer.cancel()
        reset_tool_execution_context(token)

    try:
        # Ends at the next poll tick instead of holding the thread for the
        # whole (capped) budget.
        assert "canceled" in result
        assert elapsed < 30
        assert task.read_offset == 0
        assert task.exit_notified is False
        assert "before-cancel" in bash_server.bash_output(task_id)
    finally:
        bash_server.bash_kill(task_id)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_wait_ends_honestly_when_the_user_kills_the_task(tmp_path):
    # The pathological interleaving of a user kill: the task is popped and its
    # dir reclaimed while a blocking read is still polling the log. The read
    # must tolerate the missing file and end with the kill story, never an
    # Errno 2 error, and must commit nothing.
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    started = bash_server.bash("sleep 30", "start a long background process", run_in_background=True)
    task_id = _background_task_id(started)
    task = bash_server._background_tasks[task_id]

    results: list[str] = []
    reader = threading.Thread(target=lambda: results.append(bash_server.bash_output(task_id, wait=600)))
    reader.start()
    time.sleep(0.3)
    # Pop + reclaim strictly before the process dies, so the reader cannot
    # observe the exit before the task is gone.
    bash_server._background_tasks.pop(task_id, None)
    shutil.rmtree(task.task_dir, ignore_errors=True)
    time.sleep(0.3)
    task.proc.kill()
    reader.join(timeout=30)

    assert not reader.is_alive()
    assert results == [f"[background task '{task_id}' was terminated by the user]"]
    assert task.read_offset == 0
    assert task.exit_notified is False


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_missing_log_of_a_registered_task_still_errors(tmp_path):
    # The FileNotFoundError tolerance exists ONLY for the user-kill race
    # (pop strictly precedes the rmtree, so a vanished log implies a popped
    # task). A log missing under a still-registered task is some external
    # cause and must keep the original loud error, not read as "no new
    # output, still running".
    import os

    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    started = bash_server.bash("sleep 30", "start a long background process", run_in_background=True)
    task_id = _background_task_id(started)
    task = bash_server._background_tasks[task_id]

    try:
        os.remove(task.log_path)
        result = bash_server.bash_output(task_id)
        assert result.startswith("Error:")
    finally:
        bash_server.bash_kill(task_id)


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
async def test_read_canceled_after_the_body_returns_still_commits_nothing(tmp_path):
    # The narrow window the in-body cancel check cannot see: the read finished,
    # its result exists, and the stop lands before anyone accepts it.
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    started = bash_server.bash("echo late-cancel", "start a short background process", run_in_background=True)
    task_id = _background_task_id(started)
    task = bash_server._background_tasks[task_id]
    for _ in range(100):
        if task.proc.poll() is not None:
            break
        time.sleep(0.1)
    assert task.proc.poll() is not None

    async def read_then_cancel(task_id: str) -> str:
        result = await asyncio.to_thread(bash_server.bash_output, task_id)
        asyncio.current_task().cancel()
        return result

    provider = LocalToolProvider()
    provider.register(
        "bash_output",
        "Read background output.",
        {"type": "object", "properties": {"task_id": {"type": "string"}}, "required": ["task_id"]},
        read_then_cancel,
    )
    executor = ToolExecutor(provider)
    invocation = ToolInvocation(
        tool_name="bash_output",
        arguments={"task_id": task_id},
        run_id="run_late_cancel",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )

    with pytest.raises(asyncio.CancelledError):
        await executor.execute(invocation, invocation_id="run_late_cancel:step_1:call_1:0")
    asyncio.current_task().uncancel()

    assert task.read_offset == 0
    assert task.exit_notified is False
    assert task_id in [entry.task_id for entry in background.pending_exit_notifications("")]
    try:
        output = bash_server.bash_output(task_id)
        assert "late-cancel" in output
        assert "exited with code 0" in output
    finally:
        bash_server.bash_kill(task_id)
