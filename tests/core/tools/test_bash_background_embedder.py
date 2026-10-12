"""Read-only task queries and the run-scoped termination used by the SDK."""

from __future__ import annotations

import sys

import pytest

from austere.core.tools.implementations.shell import background
from austere.core.tools.implementations.shell import posix as bash_server
from tests.helpers.bash_server import _start_background_task_as

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")


@pytest.fixture(autouse=True)
def reset_bash_server_state(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)
    yield
    background.set_task_exit_listener(None)


def _proc(task_id: str):
    return bash_server._background_tasks[task_id].proc


def test_task_state_and_invocation_lookup_peek_without_side_effects():
    task_id = _start_background_task_as("run-a")
    try:
        state = background.task_state(task_id)
        assert state is not None
        assert (state.task_id, state.command, state.owner_run_id) == (task_id, "sleep 30", "run-a")
        assert (state.exit_code, state.exit_notified) == (None, False)
        # The helper context spawns under invocation id "inv".
        assert background.task_for_invocation("inv") == state
        assert background.task_for_invocation("") is None
        assert background.task_state("does-not-exist") is None
        assert bash_server._background_tasks[task_id].read_offset == 0
    finally:
        background.kill_task_for_user(task_id, caller_run_id="run-a")
    assert background.task_state(task_id) is None


def test_terminate_tasks_for_runs_spares_other_owners():
    mine = _start_background_task_as("run-a")
    theirs = _start_background_task_as("run-b")
    mine_proc, theirs_proc = _proc(mine), _proc(theirs)
    try:
        assert background.terminate_tasks_for_runs(["run-a", ""]) == (mine,)
        assert mine_proc.poll() is not None
        assert background.task_state(mine) is None
        # A terminated task never resurfaces as a completion notification.
        assert mine not in [entry.task_id for entry in background.pending_exit_notifications("run-a")]
        assert theirs_proc.poll() is None
        assert background.task_state(theirs) is not None
    finally:
        background.kill_task_for_user(theirs, caller_run_id="run-b")
