from __future__ import annotations

import os
import re
import shlex
import sys
import threading
import time

import pytest

from austere.core.tools.flow.execution_context import (
    reset_tool_execution_context,
)
from austere.core.tools.implementations.shell import background
from austere.core.tools.implementations.shell import posix as bash_server
from tests.helpers.bash_server import (
    _background_task_id,
    _run_context_token,
    _start_background_task_as,
)

pytestmark = pytest.mark.usefixtures("reset_bash_server_state")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_bash_run_in_background_lifecycle(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])

    started = bash_server.bash(
        "echo hello-bg; sleep 30",
        "start a long-running background process",
        run_in_background=True,
    )
    assert "started background task" in started
    match = re.search(r"started background task '([0-9a-f]+)'", started)
    assert match is not None
    task_id = match.group(1)

    # Output is captured incrementally; the launch call did not block on sleep.
    output = ""
    for _ in range(50):
        output += bash_server.bash_output(task_id)
        if "hello-bg" in output:
            break
        time.sleep(0.1)
    assert "hello-bg" in output
    assert "running" in bash_server.bash_output(task_id)

    killed = bash_server.bash_kill(task_id)
    assert "killed background task" in killed
    assert "unknown background task" in bash_server.bash_output(task_id)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_user_kill_carries_the_original_spawn_invocation(tmp_path):
    task_id = _start_background_task_as("run-a")
    try:
        result = background.kill_task_for_user(task_id, caller_run_id="run-a")
        assert result.status == "killed"
        assert result.spawn_invocation_id == "inv"
    finally:
        bash_server.bash_kill(task_id)


def test_bash_output_unknown_task_id():
    assert bash_server.bash_output("does-not-exist") == "Error: unknown background task 'does-not-exist'"
    assert bash_server.bash_kill("does-not-exist") == "Error: unknown background task 'does-not-exist'"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_bash_background_forces_unbuffered_python_output(tmp_path):
    # Without PYTHONUNBUFFERED the single print would stay buffered in the
    # child until exit and bash_output would see nothing during the sleep.
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    code = "import time; print('py-line'); time.sleep(30)"
    started = bash_server.bash(
        f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}",
        "verify background python output is unbuffered",
        run_in_background=True,
    )
    match = re.search(r"started background task '([0-9a-f]+)'", started)
    assert match is not None
    task_id = match.group(1)

    try:
        output = ""
        for _ in range(50):
            output += bash_server.bash_output(task_id)
            if "py-line" in output:
                break
            time.sleep(0.1)
        assert "py-line" in output
    finally:
        bash_server.bash_kill(task_id)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_bash_kill_keeps_task_when_termination_unconfirmed(monkeypatch, tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    started = bash_server.bash("sleep 30", "start a background process", run_in_background=True)
    match = re.search(r"started background task '([0-9a-f]+)'", started)
    assert match is not None
    task_id = match.group(1)

    try:
        # Simulate a process that does not die within the grace period.
        monkeypatch.setattr(bash_server, "_terminate_process_group", lambda proc: None)
        monkeypatch.setattr(bash_server, "_wait_after_terminate", lambda proc: False)

        result = bash_server.bash_kill(task_id)
        assert "still terminating" in result
        # The task stays registered so it can be retried, inspected, and reaped.
        assert task_id in bash_server._background_tasks
        assert "unknown background task" not in bash_server.bash_output(task_id)
        # The exit was explicitly requested: when the process eventually dies,
        # it must never come back as a completion notification.
        assert bash_server._background_tasks[task_id].exit_notified is True
        assert task_id not in [entry.task_id for entry in background.pending_exit_notifications("")]
    finally:
        monkeypatch.undo()
        bash_server.bash_kill(task_id)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_background_task_owned_by_another_run_is_refused(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    task_id = _start_background_task_as("run-a")
    expected_error = f"Error: background task '{task_id}' belongs to another run."

    try:
        token = _run_context_token("run-b")
        try:
            assert bash_server.bash_kill(task_id) == expected_error
            assert bash_server.bash_output(task_id) == expected_error
        finally:
            reset_tool_execution_context(token)
        # No context at all cannot prove ownership either.
        assert bash_server.bash_kill(task_id) == expected_error
        assert bash_server.bash_output(task_id) == expected_error
        assert task_id in bash_server._background_tasks
    finally:
        token = _run_context_token("run-a")
        try:
            result = bash_server.bash_kill(task_id)
        finally:
            reset_tool_execution_context(token)
    assert "killed background task" in result


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_background_task_owner_run_can_read_and_kill(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    task_id = _start_background_task_as("run-a")

    token = _run_context_token("run-a")
    try:
        assert "running" in bash_server.bash_output(task_id)
        assert "killed background task" in bash_server.bash_kill(task_id)
    finally:
        reset_tool_execution_context(token)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_background_task_without_context_stays_unrestricted(tmp_path):
    # Tasks created outside a tool execution context (direct embedding/tests)
    # record no owner and stay reachable from any caller.
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    started = bash_server.bash("sleep 30", "start an unowned background process", run_in_background=True)
    match = re.search(r"started background task '([0-9a-f]+)'", started)
    assert match is not None
    task_id = match.group(1)

    token = _run_context_token("run-b")
    try:
        assert "running" in bash_server.bash_output(task_id)
        assert "killed background task" in bash_server.bash_kill(task_id)
    finally:
        reset_tool_execution_context(token)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_bash_kill_removes_task_directory(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    started = bash_server.bash("sleep 30", "start a background process", run_in_background=True)
    match = re.search(r"started background task '([0-9a-f]+)'", started)
    assert match is not None
    task_id = match.group(1)

    task_dir = bash_server._background_tasks[task_id].task_dir
    assert os.path.isdir(task_dir)

    result = bash_server.bash_kill(task_id)
    assert "killed background task" in result
    # A confirmed kill reclaims the task dir immediately, not at process exit.
    assert not os.path.exists(task_dir)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_background_start_reports_pid_and_notification_promise(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    started = bash_server.bash("sleep 30", "start a background process", run_in_background=True)
    match = re.search(r"started background task '([0-9a-f]+)' \(pid (\d+)\)", started)
    assert match is not None
    task_id, pid = match.group(1), int(match.group(2))

    try:
        assert pid == bash_server._background_tasks[task_id].proc.pid
        assert "notified automatically" in started
        # A still-running task is not an exit notification candidate.
        assert task_id not in [entry.task_id for entry in background.pending_exit_notifications("")]
    finally:
        bash_server.bash_kill(task_id)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_background_exit_fires_listener_and_pending_notifications(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    fired = threading.Event()
    exits: list[background.BackgroundTaskExit] = []

    def listener(task_exit: background.BackgroundTaskExit) -> None:
        exits.append(task_exit)
        fired.set()

    background.set_task_exit_listener(listener)
    token = _run_context_token("run-a")
    try:
        started = bash_server.bash("echo bg-done", "start a short background process", run_in_background=True)
    finally:
        reset_tool_execution_context(token)
    match = re.search(r"started background task '([0-9a-f]+)'", started)
    assert match is not None
    task_id = match.group(1)

    try:
        assert fired.wait(timeout=10)
        task_exit = exits[0]
        assert task_exit.task_id == task_id
        assert task_exit.command == "echo bg-done"
        assert task_exit.exit_code == 0
        assert task_exit.pid == bash_server._background_tasks[task_id].proc.pid

        pending_ids = [entry.task_id for entry in background.pending_exit_notifications("run-a")]
        assert task_id in pending_ids
        # Another run cannot see an owned task's exit.
        assert task_id not in [entry.task_id for entry in background.pending_exit_notifications("run-b")]

        background.mark_exit_notified([task_id])
        assert task_id not in [entry.task_id for entry in background.pending_exit_notifications("run-a")]
    finally:
        token = _run_context_token("run-a")
        try:
            bash_server.bash_kill(task_id)
        finally:
            reset_tool_execution_context(token)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_bash_output_on_exited_task_suppresses_pending_notification(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    started = bash_server.bash("echo seen", "start a short background process", run_in_background=True)
    match = re.search(r"started background task '([0-9a-f]+)'", started)
    assert match is not None
    task_id = match.group(1)

    try:
        task = bash_server._background_tasks[task_id]
        for _ in range(100):
            if task.proc.poll() is not None:
                break
            time.sleep(0.1)
        assert task.proc.poll() is not None
        assert task_id in [entry.task_id for entry in background.pending_exit_notifications("")]

        # The model read the exited status itself; the reminder must not repeat it.
        assert "exited with code 0" in bash_server.bash_output(task_id)
        assert task_id not in [entry.task_id for entry in background.pending_exit_notifications("")]
    finally:
        bash_server.bash_kill(task_id)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_running_task_count_follows_ownership_and_exit(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    task_id = _start_background_task_as("run-a")

    try:
        assert background.running_task_count("run-a") == 1
        # Same ownership rule as pending_exit_notifications: another run sees none.
        assert background.running_task_count("run-b") == 0
    finally:
        token = _run_context_token("run-a")
        try:
            bash_server.bash_kill(task_id)
        finally:
            reset_tool_execution_context(token)

    # A killed task leaves the registry, an exited one stays but stops counting.
    assert background.running_task_count("run-a") == 0
    started = bash_server.bash("echo done-bg", "start a short background process", run_in_background=True)
    exited_id = _background_task_id(started)
    try:
        task = bash_server._background_tasks[exited_id]
        for _ in range(100):
            if task.proc.poll() is not None:
                break
            time.sleep(0.1)
        assert task.proc.poll() is not None
        assert background.running_task_count("") == 0
    finally:
        bash_server.bash_kill(exited_id)


def _wait_for(predicate, *, attempts: int = 100):
    for _ in range(attempts):
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    return predicate()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_output_tail_peek_is_pure_and_owned(tmp_path):
    # The panel detail page polls this while the user reads it. Reading must
    # neither advance the agent's read offset nor mark the exit seen: the
    # agent still gets every byte and its notification from its own drain.
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    task_id = _start_background_task_as("run-a", "printf 'one\\ntwo\\nthree\\n'; sleep 30")
    task = bash_server._background_tasks[task_id]
    before = (task.read_offset, task.exit_notified, task.end_reported)
    try:
        peek = _wait_for(lambda: (p := background.peek_task_output_tail("run-a", task_id)) and "three" in p.lines and p)
        assert peek.lines == ("one", "two", "three")
        assert peek.exit_code is None
        assert peek.command.endswith("sleep 30")
        assert peek.explanation == "start an owned background process"
        assert background.peek_task_output_tail("run-a", task_id, max_lines=2).lines == ("two", "three")
        assert (task.read_offset, task.exit_notified, task.end_reported) == before
        assert background.peek_task_output_tail("run-b", task_id) is None
        assert background.peek_task_output_tail("run-a", "missing") is None
    finally:
        token = _run_context_token("run-a")
        try:
            output = bash_server.bash_output(task_id)
            bash_server.bash_kill(task_id)
        finally:
            reset_tool_execution_context(token)
    # The agent's own read still sees everything the peek showed.
    assert "one" in output and "three" in output


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_output_tail_peek_reports_the_exit_code_without_consuming_it(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    task_id = _start_background_task_as("run-a", "echo done; exit 3")
    task = bash_server._background_tasks[task_id]
    try:
        peek = _wait_for(
            lambda: (p := background.peek_task_output_tail("run-a", task_id)) and p.exit_code is not None and p
        )
        assert peek.exit_code == 3
        assert peek.lines == ("done",)
        assert not task.exit_notified
        assert [item.task_id for item in background.pending_exit_notifications("run-a")] == [task_id]
    finally:
        token = _run_context_token("run-a")
        try:
            bash_server.bash_kill(task_id)
        finally:
            reset_tool_execution_context(token)


def test_log_tail_window_drops_its_cut_first_line_and_holds_an_unfinished_character(tmp_path):
    log = tmp_path / "log"
    log.write_bytes("第一行\n第二行\n第三行\n".encode())
    # 12 bytes back lands inside "第二行"; that cut line is dropped whole.
    assert background._log_tail(str(log), max_bytes=12, max_lines=10, final=True) == ("第三行",)
    log.write_bytes(b"ok\n" + "第".encode()[:2])
    assert background._log_tail(str(log), max_bytes=1024, max_lines=10, final=False) == ("ok",)
    assert background._log_tail(str(tmp_path / "missing"), max_bytes=1024, max_lines=10, final=True) == ()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_running_task_rows_are_a_pure_peek(tmp_path):
    # The status row shows these rows while the user just looks at the prompt.
    # If reading them consumed output or marked the exit seen, glancing at a
    # task would silently swallow the completion notification the model is
    # still owed — bash_output is the ONLY drain.
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    task_id = _start_background_task_as("run-a")
    task = bash_server._background_tasks[task_id]
    before = (task.read_offset, task.exit_notified)

    try:
        rows = background.running_task_rows("run-a")
        assert [row.task_id for row in rows] == [task_id]
        assert rows[0].command == "sleep 30"
        # Recorded at spawn: the frontend's row says why the task is up long
        # after the call block scrolled away.
        assert rows[0].explanation == "start an owned background process"
        assert rows[0].elapsed_seconds >= 0.0
        assert (task.read_offset, task.exit_notified) == before
        # Same ownership rule as running_task_count, and the count is derived
        # from these rows so the two can never disagree.
        assert background.running_task_rows("run-b") == ()
        assert background.running_task_count("run-a") == len(background.running_task_rows("run-a"))
    finally:
        token = _run_context_token("run-a")
        try:
            bash_server.bash_kill(task_id)
        finally:
            reset_tool_execution_context(token)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_user_kill_terminates_and_snapshots_the_log(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    started = bash_server.bash(
        "echo user-kill-me; sleep 30",
        "start a background process",
        run_in_background=True,
    )
    task_id = _background_task_id(started)
    task = bash_server._background_tasks[task_id]
    for _ in range(100):
        if os.path.getsize(task.log_path) > 0:
            break
        time.sleep(0.1)

    result = background.kill_task_for_user(task_id, caller_run_id="run-user")

    assert result.status == "killed"
    assert result.command == "echo user-kill-me; sleep 30"
    # The snapshot is taken from offset 0 — with the task dir reclaimed it is
    # the only surviving copy of the output.
    assert "user-kill-me" in result.log_text
    assert task_id not in bash_server._background_tasks
    assert not os.path.exists(task.task_dir)
    # A user-killed task never becomes a completion notification; the caller
    # stashes a user-kill notice instead.
    assert task_id not in [entry.task_id for entry in background.pending_exit_notifications("")]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_user_kill_suppresses_the_exit_notification_before_the_signal(tmp_path, monkeypatch):
    # The exit watcher thread rings the wake doorbell the instant the SIGKILL
    # lands, and an idle REPL's wake peek can run in the window before the
    # kill's pop. Suppression must therefore precede the signal — a task that
    # dies unsuppressed-but-registered would deliver a "killed by signal 9"
    # completion notification alongside the user-kill notice.
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    started = bash_server.bash("sleep 30", "start a background process", run_in_background=True)
    task_id = _background_task_id(started)
    task = bash_server._background_tasks[task_id]

    notified_at_signal_time: list[bool] = []
    original_terminate = bash_server._background_registry._terminate

    def spying_terminate(proc):
        notified_at_signal_time.append(task.exit_notified)
        original_terminate(proc)

    monkeypatch.setattr(bash_server._background_registry, "_terminate", spying_terminate)

    result = background.kill_task_for_user(task_id, caller_run_id="run-user")

    assert result.status == "killed"
    assert notified_at_signal_time == [True]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_user_kill_leaves_an_exited_task_untouched(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    started = bash_server.bash("echo already-done", "start a short background process", run_in_background=True)
    task_id = _background_task_id(started)
    task = bash_server._background_tasks[task_id]
    for _ in range(100):
        if task.proc.poll() is not None:
            break
        time.sleep(0.1)
    assert task.proc.poll() is not None

    try:
        result = background.kill_task_for_user(task_id, caller_run_id="run-user")
        assert result.status == "already_exited"
        assert result.exit_code == 0
        # Untouched: the pending completion notification flows instead of a
        # kill notice claiming an exit that was not the user's doing.
        assert task_id in bash_server._background_tasks
        assert task.exit_notified is False
        assert task_id in [entry.task_id for entry in background.pending_exit_notifications("")]
    finally:
        bash_server.bash_kill(task_id)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_user_kill_requires_provable_ownership(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    task_id = _start_background_task_as("run-a")

    try:
        assert background.kill_task_for_user(task_id, caller_run_id="run-b").status == "not_owner"
        # Fail closed: an empty caller cannot prove ownership of anything.
        assert background.kill_task_for_user(task_id, caller_run_id="").status == "not_owner"
        assert task_id in bash_server._background_tasks
    finally:
        result = background.kill_task_for_user(task_id, caller_run_id="run-a")
    assert result.status == "killed"
    assert background.kill_task_for_user("does-not-exist", caller_run_id="run-a").status == "not_found"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_killed_task_leaves_no_pending_notification(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    started = bash_server.bash("sleep 30", "start a background process", run_in_background=True)
    match = re.search(r"started background task '([0-9a-f]+)'", started)
    assert match is not None
    task_id = match.group(1)

    assert "killed background task" in bash_server.bash_kill(task_id)
    # The kill popped the task from the registry: the agent asked for the
    # exit, so it never becomes a completion notification.
    assert task_id not in [entry.task_id for entry in background.pending_exit_notifications("")]
