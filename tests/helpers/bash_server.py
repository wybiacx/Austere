from __future__ import annotations

import re

from austere.core.tools.flow.execution_context import (
    ToolExecutionContext,
    reset_tool_execution_context,
    set_tool_execution_context,
)
from austere.core.tools.implementations.shell import posix as bash_server


def _run_context_token(run_id: str):
    return set_tool_execution_context(
        ToolExecutionContext(
            run_id=run_id,
            step_id="step",
            node_id="tools",
            invocation_id="inv",
            checkpoint_id="",
        )
    )


def _start_background_task_as(run_id: str, command: str = "sleep 30") -> str:
    token = _run_context_token(run_id)
    try:
        started = bash_server.bash(command, "start an owned background process", run_in_background=True)
    finally:
        reset_tool_execution_context(token)
    match = re.search(r"started background task '([0-9a-f]+)'", started)
    assert match is not None
    return match.group(1)


def _background_task_id(started: str) -> str:
    match = re.search(r"started background task '([0-9a-f]+)'", started)
    assert match is not None
    return match.group(1)
