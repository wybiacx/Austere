"""Shell-server state fixtures shared by the bash and OS-sandbox test modules.

Not autouse: each consuming module opts in with ``pytestmark = pytest.mark.usefixtures(...)``
so the rest of tests/core/tools keeps its own isolation. Opting in by string also avoids a
cross-module fixture import that Ruff F401 would silently remove.
"""

from __future__ import annotations

import pytest

from austere.core.tools.implementations.shell import background
from austere.core.tools.implementations.shell import posix as bash_server


@pytest.fixture
def reset_bash_server_state(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)
    yield
    # The exit listener is a process-global slot; a leaked one would receive
    # exits from later tests' tasks.
    background.set_task_exit_listener(None)


@pytest.fixture
def reset_sandbox_bash_state(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)
    yield
    # Sandbox tests reconfigure the server; restore host mode for the next module.
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)
