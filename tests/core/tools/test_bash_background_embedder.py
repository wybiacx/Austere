"""Registry queries, run-scoped termination, and model/user kill arbitration."""

from __future__ import annotations

import sys
import threading

import pytest

from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.execution_context import reset_tool_execution_context
from austere.core.tools.implementations.shell import background
from austere.core.tools.implementations.shell import posix as bash_server
from tests.helpers.bash_server import _background_task_id, _run_context_token, _start_background_task_as

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")


@pytest.fixture(autouse=True)
def reset_bash_server_state(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)
    yield
    background.set_task_exit_listener(None)


def _registered(task_id: str) -> bool:
    return task_id in bash_server._background_tasks


def _agent_kill(task_id: str, *, terminate=None, wait_after_terminate=None):
    token = _run_context_token("run-a")
    try:
        return background.kill_task(
            bash_server._background_registry,
            task_id,
            terminate=terminate or bash_server._terminate_process_group,
            wait_after_terminate=wait_after_terminate or bash_server._wait_after_terminate,
            tool_name="bash_kill",
            structured=True,
        )
    finally:
        reset_tool_execution_context(token)


def _start_exited_task_as(run_id: str) -> str:
    token = _run_context_token(run_id)
    try:
        started = bash_server.bash("true", "exit at once", run_in_background=True)
    finally:
        reset_tool_execution_context(token)
    task_id = _background_task_id(started)
    bash_server._background_tasks[task_id].proc.wait(5)
    return task_id


def _agent_read(task_id: str):
    token = _run_context_token("run-a")
    try:
        return background.read_task_output(bash_server._background_registry, task_id, preserve_full_output=True)
    finally:
        reset_tool_execution_context(token)


def test_invocation_lookup_peeks_without_side_effects():
    task_id = _start_background_task_as("run-a")
    try:
        # The helper context spawns under invocation id "inv".
        state = background.task_for_invocation("inv")
        assert state is not None
        assert (state.task_id, state.command, state.owner_run_id) == (task_id, "sleep 30", "run-a")
        assert (state.exit_code, state.exit_notified) == (None, False)
        assert background.task_for_invocation("") is None
        assert bash_server._background_tasks[task_id].read_offset == 0
    finally:
        background.kill_task_for_user(task_id, caller_run_id="run-a")


def test_terminate_tasks_for_runs_spares_other_owners():
    mine = _start_background_task_as("run-a")
    theirs = _start_background_task_as("run-b")
    mine_proc, theirs_proc = bash_server._background_tasks[mine].proc, bash_server._background_tasks[theirs].proc
    try:
        assert background.terminate_tasks_for_runs(["run-a", ""]) == (mine,)
        assert mine_proc.poll() is not None and not _registered(mine)
        # A terminated task never resurfaces as a completion notification.
        assert mine not in [entry.task_id for entry in background.pending_exit_notifications("run-a")]
        assert theirs_proc.poll() is None and _registered(theirs)
    finally:
        background.kill_task_for_user(theirs, caller_run_id="run-b")


def test_model_kill_reports_structurally_only_what_it_killed():
    task_id = _start_background_task_as("run-a")
    result = _agent_kill(task_id)
    assert isinstance(result, ToolResult)
    assert result.text.startswith(f"[killed background task '{task_id}'")
    assert result.display_metadata == {"background_kill": {"task_id": task_id}}
    assert _agent_kill(task_id) == f"Error: unknown background task '{task_id}'"


def test_only_the_first_observation_of_an_exit_is_reported():
    read_twice = _start_exited_task_as("run-a")
    notified = _start_exited_task_as("run-a")
    try:
        reads = [_agent_read(read_twice), _agent_read(read_twice)]
        assert [read.display_metadata for read in reads] == [
            {"background_exit": {"task_id": read_twice, "exit_code": 0}},
            {},
        ]
        # A delivered completion notice already told the agent.
        background.mark_exit_notified([notified])
        assert _agent_read(notified).display_metadata == {}
    finally:
        _agent_kill(read_twice)
        _agent_kill(notified)


def test_killing_an_exited_task_reports_only_an_unseen_exit():
    unseen = _start_exited_task_as("run-a")
    seen = _start_exited_task_as("run-a")
    background.mark_exit_notified([seen])

    # The kill pops the task, so no completion notice can follow: this result
    # is how the agent learns the exit, and it was not the agent's doing.
    assert _agent_kill(unseen).display_metadata == {"background_exit": {"task_id": unseen, "exit_code": 0}}
    assert _agent_kill(seen).display_metadata == {}
    assert not _registered(unseen) and not _registered(seen)


def test_retried_agent_kill_reports_the_kill_after_an_unconfirmed_death():
    task_id = _start_background_task_as("run-a")
    proc = bash_server._background_tasks[task_id].proc
    first = _agent_kill(task_id, terminate=lambda proc: None, wait_after_terminate=lambda proc: False)
    assert first == f"[background task '{task_id}' still terminating; retry bash_kill]"
    # The requested termination lands between the two calls.
    bash_server._terminate_process_group(proc)
    proc.wait(5)

    retried = _agent_kill(task_id)
    assert retried.display_metadata == {"background_kill": {"task_id": task_id}}


def test_agent_calls_during_a_host_kill_defer_to_the_kill_notice():
    task_id = _start_background_task_as("run-a")
    task = bash_server._background_tasks[task_id]
    snapshotting, release = threading.Event(), threading.Event()
    original = background._read_new_chunk

    def held_snapshot(task_, offset, *, flush_partial=False):
        # Hold only the kill's full-log snapshot: process dead, task not popped.
        if not snapshotting.is_set():
            snapshotting.set()
            release.wait(5)
        return original(task_, offset, flush_partial=flush_partial)

    background._read_new_chunk = held_snapshot
    try:
        result: list = []
        killer = threading.Thread(
            target=lambda: result.append(background.kill_task_for_user(task_id, caller_run_id="run-a"))
        )
        killer.start()
        assert snapshotting.wait(5)
        assert task.proc.poll() is not None and _registered(task_id)

        token = _run_context_token("run-a")
        try:
            read = bash_server.bash_output(task_id)
        finally:
            reset_tool_execution_context(token)
        killed_by_agent = _agent_kill(task_id)
        assert read == killed_by_agent == f"[background task '{task_id}' was terminated by the user]"
        assert task.read_offset == 0 and task.user_kill_pending
    finally:
        release.set()
        background._read_new_chunk = original
        killer.join(5)
    assert result[0].status == "killed"
    assert not _registered(task_id)


def test_host_kill_finishing_inside_a_model_kill_wins_the_claim():
    task_id = _start_background_task_as("run-a")
    host: list = []

    def host_kills_meanwhile(proc):
        # The model passed its checks; the user's kill runs to completion
        # (pop included) before the model's own pop. The model's signal is a
        # no-op so the process is alive when the user's kill looks at it.
        host.append(background.kill_task_for_user(task_id, caller_run_id="run-a"))
        return bash_server._wait_after_terminate(proc)

    result = _agent_kill(task_id, terminate=lambda proc: None, wait_after_terminate=host_kills_meanwhile)

    assert host[0].status == "killed"
    assert result == f"[background task '{task_id}' was terminated by the user]"
    assert not _registered(task_id)


def test_host_kill_starting_inside_a_model_kill_takes_over_the_claim():
    task_id = _start_background_task_as("run-a")
    host_marked, host_may_pop = threading.Event(), threading.Event()
    original = background._read_new_chunk
    host: list = []

    def host_snapshot(task_, offset, *, flush_partial=False):
        # Only the user's kill reads here: it has marked and signalled.
        host_marked.set()
        host_may_pop.wait(5)
        return original(task_, offset, flush_partial=flush_partial)

    def host_starts_meanwhile(proc):
        killer.start()
        assert host_marked.wait(5)
        return bash_server._wait_after_terminate(proc)

    killer = threading.Thread(target=lambda: host.append(background.kill_task_for_user(task_id, caller_run_id="run-a")))
    background._read_new_chunk = host_snapshot
    try:
        result = _agent_kill(task_id, terminate=lambda proc: None, wait_after_terminate=host_starts_meanwhile)
    finally:
        host_may_pop.set()
        killer.join(5)
        background._read_new_chunk = original

    # The model's process check found it dead, but the user's kill is the one
    # that ended it and is still finishing: the model claims nothing.
    assert result == f"[background task '{task_id}' was terminated by the user]"
    assert host[0].status == "killed"
    assert not _registered(task_id)
