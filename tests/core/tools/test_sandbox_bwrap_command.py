from __future__ import annotations

import os
import shlex

import pytest

from austere.core.tools.implementations.shell import posix as bash_server
from austere.core.tools.implementations.shell.sandbox import (
    BwrapBackend,
    SandboxSpec,
)


@pytest.fixture(autouse=True)
def reset_bash_server_state(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)
    yield
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)


def test_bwrap_command_binds_roots(tmp_path):
    spec = SandboxSpec(writable_roots=(str(tmp_path),))
    argv = shlex.split(BwrapBackend().wrap_command("echo hi", spec))

    real = os.path.realpath(str(tmp_path))
    assert argv[:4] == ["bwrap", "--ro-bind", "/", "/"]
    assert "--die-with-parent" in argv
    assert "--new-session" in argv
    bind_index = argv.index("--bind")
    assert argv[bind_index + 1 : bind_index + 3] == [real, real]
    separator = argv.index("--")
    assert argv[separator + 1 :] == ["bash", "-c", "echo hi"]


def test_bwrap_command_binds_tmp_writable(tmp_path):
    spec = SandboxSpec(writable_roots=(str(tmp_path),))
    argv = shlex.split(BwrapBackend().wrap_command("echo hi", spec))

    # /tmp is bound writable so programs that hardcode it (instead of TMPDIR)
    # work inside the sandbox.
    joined = " ".join(argv)
    assert "--bind /tmp /tmp" in joined


def test_bwrap_command_binds_var_tmp_when_present(tmp_path):
    if not os.path.isdir("/var/tmp"):
        pytest.skip("no /var/tmp on this host")
    spec = SandboxSpec(writable_roots=(str(tmp_path),))
    argv = shlex.split(BwrapBackend().wrap_command("echo hi", spec))

    # /var/tmp is persistent shared scratch (same class as /tmp), bound writable
    # only when it exists so a container without it does not fail every command.
    assert "--bind /var/tmp /var/tmp" in " ".join(argv)


def test_bwrap_command_does_not_isolate_network(tmp_path):
    # Step 1 shares the host network namespace so host 127.0.0.1 services are
    # reachable; no --unshare-net and no socket-dir shadowing.
    spec = SandboxSpec(writable_roots=(str(tmp_path),))
    argv = shlex.split(BwrapBackend().wrap_command("echo hi", spec))

    assert "--unshare-net" not in argv
    assert "--tmpfs" not in argv
