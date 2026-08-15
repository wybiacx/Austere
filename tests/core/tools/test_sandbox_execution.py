from __future__ import annotations

import os
import shlex
import subprocess

import pytest

from austere.core.tools.implementations.shell import posix as bash_server
from austere.core.tools.implementations.shell.sandbox import (
    _darwin_user_scratch_dirs,
)
from tests.helpers.shell_sandbox import (
    _BACKEND,
    _text,
    requires_sandbox,
)


@pytest.fixture(autouse=True)
def reset_bash_server_state(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)
    yield
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)


@requires_sandbox
def test_sandbox_execution_allows_writes_inside_workspace(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    bash_server.configure(mode="sandbox", workspace=[str(workspace)])

    result = bash_server.bash("echo data > f.txt && cat f.txt", "sandbox workspace write test")

    assert "data" in result
    assert (workspace / "f.txt").read_text().strip() == "data"


@requires_sandbox
def test_sandbox_execution_allows_writes_to_tmp(tmp_path):
    # Programs that hardcode /tmp (rather than honoring TMPDIR) must work.
    workspace = tmp_path / "ws"
    workspace.mkdir()
    bash_server.configure(mode="sandbox", workspace=[str(workspace)])

    marker = f"/tmp/austere_sbx_tmp_{os.getpid()}.txt"
    result = bash_server.bash(
        f"echo tmp-ok > {shlex.quote(marker)} && cat {shlex.quote(marker)} && rm -f {shlex.quote(marker)}",
        "sandbox /tmp write test",
    )

    assert "tmp-ok" in result
    assert "[exit code: 0]" in result


@requires_sandbox
def test_sandbox_execution_allows_writes_to_var_tmp(tmp_path):
    # /var/tmp is persistent shared scratch some tools hardcode; it must work.
    if not os.path.isdir("/var/tmp"):
        pytest.skip("no /var/tmp on this host")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    bash_server.configure(mode="sandbox", workspace=[str(workspace)])

    marker = f"/var/tmp/austere_sbx_vartmp_{os.getpid()}.txt"
    try:
        result = bash_server.bash(
            f"echo vartmp-ok > {shlex.quote(marker)} && cat {shlex.quote(marker)}",
            "sandbox /var/tmp write test",
        )
        assert "vartmp-ok" in result
        assert "[exit code: 0]" in result
    finally:
        if os.path.exists(marker):
            os.remove(marker)


@requires_sandbox
def test_sandbox_execution_allows_writes_to_darwin_user_temp_dir(tmp_path):
    # macOS toolchain shims (git, cc via xcrun) write their cache under
    # DARWIN_USER_TEMP_DIR, which no env var can redirect; it must be writable.
    if not _darwin_user_scratch_dirs():
        pytest.skip("no Darwin per-user scratch dirs on this host")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    bash_server.configure(mode="sandbox", workspace=[str(workspace)])

    # scratch[0] is the per-user temp dir (already realpath'd). Use a literal
    # path so cleanup is a plain os.remove — a `rm "$(getconf …)"` would trip the
    # runtime-expanded-deletion-target guard, not the sandbox.
    marker = os.path.join(_darwin_user_scratch_dirs()[0], f"austere_sbx_darwin_{os.getpid()}.txt")
    try:
        result = bash_server.bash(
            f"echo darwin-ok > {shlex.quote(marker)} && cat {shlex.quote(marker)}",
            "sandbox Darwin temp dir write test",
        )
        assert "darwin-ok" in result
        assert "[exit code: 0]" in result
    finally:
        if os.path.exists(marker):
            os.remove(marker)


@requires_sandbox
def test_sandbox_execution_uses_real_home_and_redirects_cache(tmp_path):
    # Read-real, write-sandbox: HOME stays at the real home so tools read the
    # user's real config/identity (git, cargo, rustup, ...), while the write-hot
    # cache is redirected into the writable runtime dir. Writes under the real
    # home remain denied by the OS sandbox (covered by the outside-write test).
    workspace = tmp_path / "ws"
    workspace.mkdir()
    bash_server.configure(mode="sandbox", workspace=[str(workspace)])

    result = bash_server.bash("printenv HOME; printenv XDG_CACHE_HOME", "sandbox env check")

    assert os.path.expanduser("~") in result  # real home, not a throwaway dir
    assert "austere_bash_" in result  # XDG_CACHE_HOME under the per-call runtime dir
    assert "[exit code: 0]" in result


@requires_sandbox
def test_sandbox_execution_blocks_writes_outside_workspace(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    # Target the filesystem root: it is outside the workspace, the runtime dir,
    # /tmp, and the Darwin per-user scratch dirs. (tmp_path and the test HOME both
    # live under those writable roots now, so neither is a valid "outside" target.)
    outside_target = f"/austere_sbx_should_not_write_{os.getpid()}.txt"
    bash_server.configure(mode="sandbox", workspace=[str(workspace)])

    try:
        result = bash_server.bash(
            f"echo x > {shlex.quote(outside_target)}",
            "sandbox outside write test",
        )

        assert not os.path.exists(outside_target)
        # The write is denied by the sandbox; the command's own (non-zero) error
        # is returned verbatim — no heuristic "sandbox=false" rewrite.
        assert "[exit code: 0]" not in _text(result)
    finally:
        if os.path.exists(outside_target):
            os.remove(outside_target)


@requires_sandbox
def test_sandbox_false_escape_runs_unsandboxed(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    outside_target = os.path.join(os.path.expanduser("~"), f".austere_escape_{os.getpid()}.txt")
    bash_server.configure(mode="sandbox", workspace=[str(workspace)])
    try:
        # sandbox=false removes confinement, so the out-of-bounds write succeeds
        # and the run returns a plain string (no deny result).
        result = bash_server.bash(
            f"echo x > {shlex.quote(outside_target)}",
            "escape test",
            sandbox=False,
        )
        assert os.path.exists(outside_target)
        assert isinstance(result, str)
        assert "[exit code: 0]" in result
    finally:
        if os.path.exists(outside_target):
            os.remove(outside_target)
        bash_server.configure(mode="host", workspace=[str(workspace)])


@requires_sandbox
def test_sandbox_execution_reaches_host_loopback_service(tmp_path):
    # A coding agent must reach host 127.0.0.1 services (dev servers, DBs,
    # proxies) to debug. The sandbox shares the host network namespace, so a
    # server started here on the host is reachable from inside the sandbox.
    # This is the capability the Step 1 "no network isolation" decision buys —
    # notably it also holds on Linux, where an isolated netns would break it.
    import socket
    import threading

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def serve():
        try:
            conn, _ = srv.accept()
            conn.sendall(b"HELLO")
            conn.close()
        except OSError:
            pass

    threading.Thread(target=serve, daemon=True).start()

    workspace = tmp_path / "ws"
    workspace.mkdir()
    bash_server.configure(mode="sandbox", workspace=[str(workspace)])
    try:
        script = (
            "python3 - <<'PY'\n"
            "import socket\n"
            f"c = socket.socket(); c.settimeout(3); c.connect(('127.0.0.1', {port}))\n"
            "print('GOT', c.recv(5).decode())\n"
            "PY"
        )
        result = bash_server.bash(script, "sandbox reaches host loopback", timeout=60)
        assert "GOT HELLO" in result
        assert "[exit code: 0]" in result
    finally:
        srv.close()


@requires_sandbox
def test_sandbox_execution_probe_command_runs():
    completed = subprocess.run(
        ["true"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=5,
    )
    assert completed.returncode == 0
    assert _BACKEND is not None
    assert _BACKEND.available() is True


@requires_sandbox
def test_sandbox_real_denial_returns_marked_result_with_hint(tmp_path):
    from austere.core.tools.contracts.result import ToolResult
    from austere.core.tools.implementations.shell.runner import SANDBOX_DENIAL_DATA_KEY, SANDBOX_DENIAL_HINT

    ws = tmp_path / "ws"
    ws.mkdir()
    bash_server.configure(mode="sandbox", workspace=[str(ws)])
    outside_target = f"/austere_sbx_denial_{os.getpid()}.txt"

    try:
        result = bash_server.bash(
            f"echo x > {shlex.quote(outside_target)}",
            "sandbox real denial detection test",
        )
    finally:
        if os.path.exists(outside_target):
            os.remove(outside_target)

    assert isinstance(result, ToolResult)
    assert result.data == {SANDBOX_DENIAL_DATA_KEY: True}
    assert result.text.endswith(SANDBOX_DENIAL_HINT)
