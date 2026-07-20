"""Tests for OS sandbox backends and the sandbox-mode facade wiring.

Unit tests cover the generated Seatbelt profile / bwrap argv without needing
the tools installed; facade tests use a recording fake backend; integration
tests run real sandboxed commands and are skipped when the host has no
available backend.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import time

import pytest

from austere.core.tools.implementations.shell import posix as bash_server
from austere.core.tools.implementations.shell import sandbox as sandbox_module
from austere.core.tools.implementations.shell.sandbox import (
    BwrapBackend,
    SandboxSpec,
    SeatbeltBackend,
    _darwin_user_scratch_dirs,
    _sbpl_quote,
    _sbpl_regex_quote,
    select_backend,
)


@pytest.fixture(autouse=True)
def reset_bash_server_state(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)
    yield
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)


# --- Seatbelt profile generation -------------------------------------------


def test_seatbelt_profile_confines_writes(tmp_path):
    spec = SandboxSpec(writable_roots=(str(tmp_path),))
    wrapped = SeatbeltBackend().wrap_command("echo hi", spec)

    argv = shlex.split(wrapped)
    assert argv[0] == "sandbox-exec"
    assert argv[1] == "-p"
    assert argv[3:] == ["bash", "-c", "echo hi"]

    profile = argv[2]
    real = os.path.realpath(str(tmp_path))
    assert "(version 1)" in profile
    assert "(allow default)" in profile
    assert "(deny file-write*)" in profile
    assert f"(subpath {_sbpl_quote(real)})" in profile
    # /tmp and /var/tmp are always writable shared scratch (resolve under
    # /private on macOS).
    assert f"(subpath {_sbpl_quote(os.path.realpath('/tmp'))})" in profile
    assert f"(subpath {_sbpl_quote(os.path.realpath('/var/tmp'))})" in profile
    assert '(literal "/dev/null")' in profile


def test_seatbelt_profile_does_not_restrict_network(tmp_path):
    # Step 1 sandbox isolates filesystem writes only; network is left at
    # (allow default) so a coding agent can reach host 127.0.0.1 services.
    spec = SandboxSpec(writable_roots=(str(tmp_path),))
    profile = shlex.split(SeatbeltBackend().wrap_command("echo hi", spec))[2]

    assert "network" not in profile


def test_seatbelt_profile_resolves_symlinked_roots(tmp_path, create_symlink):
    target = tmp_path / "real-root"
    target.mkdir()
    link = tmp_path / "link-root"
    create_symlink(link, target, target_is_directory=True)

    spec = SandboxSpec(writable_roots=(str(link),))
    profile = shlex.split(SeatbeltBackend().wrap_command("echo hi", spec))[2]

    assert f"(subpath {_sbpl_quote(os.path.realpath(str(target)))})" in profile
    assert '"' + str(link) + '"' not in profile


def test_seatbelt_profile_escapes_quotes_and_backslashes_in_roots(tmp_path):
    weird = str(tmp_path / 'we"ird') + "\\root"

    spec = SandboxSpec(writable_roots=(weird,))
    profile = shlex.split(SeatbeltBackend().wrap_command("echo hi", spec))[2]

    assert f"(subpath {_sbpl_quote(os.path.realpath(weird))})" in profile


def test_seatbelt_profile_allows_darwin_user_scratch_dirs(tmp_path):
    # The Xcode toolchain (xcrun, and the git/cc shims) hardcodes the per-user
    # DARWIN_USER_{TEMP,CACHE}_DIR via confstr, bypassing TMPDIR/XDG; the profile
    # must grant them or every toolchain command fails its cache write.
    scratch = _darwin_user_scratch_dirs()
    if not scratch:  # non-macOS host: nothing to grant
        pytest.skip("no Darwin per-user scratch dirs on this host")
    profile = shlex.split(SeatbeltBackend().wrap_command("echo hi", SandboxSpec(writable_roots=(str(tmp_path),))))[2]
    for path in scratch:
        assert path == os.path.realpath(path)  # resolved (Seatbelt matches real paths)
        assert f'(subpath "{path}")' in profile


# --- bwrap argv generation ---------------------------------------------------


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


# --- backend selection -------------------------------------------------------


class _FakeBackend:
    def __init__(self, name: str, available: bool) -> None:
        self.name = name
        self._available = available

    def available(self) -> bool:
        return self._available

    def wrap_command(self, command: str, spec: SandboxSpec) -> str:
        return command

    def preexec(self, spec: SandboxSpec) -> None:
        return None


def test_select_backend_returns_first_available(monkeypatch):
    first = _FakeBackend("first", available=False)
    second = _FakeBackend("second", available=True)
    monkeypatch.setattr(sandbox_module, "_BACKEND_ORDER", (first, second))

    assert sandbox_module.select_backend() is second


def test_select_backend_returns_none_when_all_unavailable(monkeypatch):
    monkeypatch.setattr(sandbox_module, "_BACKEND_ORDER", (_FakeBackend("first", available=False),))

    assert sandbox_module.select_backend() is None


def test_probe_executes_real_wrapped_command(monkeypatch):
    recorded = {}

    class FakeCompleted:
        returncode = 0

    def fake_run(argv, **kwargs):
        recorded["argv"] = argv
        return FakeCompleted()

    monkeypatch.setattr(sandbox_module.subprocess, "run", fake_run)

    backend = _RecordingBackend()
    assert sandbox_module._probe_wrapped_ok(backend) is True
    # The probe must execute the backend's own wrap_command output with the
    # strictest spec, so probe and execution paths can never diverge.
    assert recorded["argv"] == ["bash", "-c", "true"]
    call = backend.calls[0]
    assert call["command"] == "true"
    assert call["spec"] == SandboxSpec()


# --- facade wiring with a recording fake backend -----------------------------


class _CompletedFakeProc:
    pid = 123
    returncode = 0

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode


class _RecordingBackend:
    name = "recording"

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.preexec_specs: list[SandboxSpec] = []

    def available(self) -> bool:
        return True

    def wrap_command(self, command: str, spec: SandboxSpec) -> str:
        self.calls.append(
            {
                "command": command,
                "spec": spec,
                # Captured at wrap time: every writable root must already exist.
                "roots_exist": tuple(os.path.isdir(root) for root in spec.writable_roots),
            }
        )
        return command

    def preexec(self, spec: SandboxSpec) -> None:
        self.preexec_specs.append(spec)


def test_sandbox_spec_none_without_backend(monkeypatch, tmp_path):
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", None)
    assert bash_server._sandbox_spec(True, (str(tmp_path),)) is None


def test_sandbox_spec_none_in_host_mode(monkeypatch, tmp_path):
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", _RecordingBackend())
    assert bash_server._sandbox_spec(False, (str(tmp_path),)) is None


def test_sandbox_spec_realpaths_roots_when_sandboxed(monkeypatch, tmp_path):
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", _RecordingBackend())
    spec = bash_server._sandbox_spec(True, (str(tmp_path),))
    assert spec is not None
    assert spec.writable_roots == (os.path.realpath(str(tmp_path)),)


def test_sandbox_preexec_invokes_backend_with_spec(monkeypatch, tmp_path):
    # The preexec seam must actually reach the backend, or a preexec-type
    # backend (e.g. Landlock) would be selected but apply no isolation.
    backend = _RecordingBackend()
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", backend)
    spec = bash_server._sandbox_spec(True, (str(tmp_path),))

    bash_server._sandbox_preexec(spec)

    assert backend.preexec_specs == [spec]


def test_sandbox_preexec_noop_without_spec(monkeypatch):
    backend = _RecordingBackend()
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", backend)

    bash_server._sandbox_preexec(None)  # host mode / no backend — must not raise

    assert backend.preexec_specs == []


def test_bash_sandbox_mode_wraps_with_workspace_and_runtime_roots(monkeypatch, tmp_path):
    captured = {}

    class FakeProc:
        pid = 123
        returncode = 0

        def wait(self, timeout=None):
            return 0

    backend = _RecordingBackend()
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", backend)
    bash_server.configure(mode="sandbox", workspace=[str(tmp_path)])

    def fake_popen(*args, **kwargs):
        captured.update(kwargs)
        return FakeProc()

    monkeypatch.setattr(bash_server.subprocess, "Popen", fake_popen)

    result = bash_server.bash("echo ok", "sandbox wrap smoke test")

    assert "[exit code: 0]" in result
    assert captured["cwd"] == str(tmp_path)
    assert len(backend.calls) == 1
    call = backend.calls[0]
    assert call["command"] == "echo ok"
    roots = call["spec"].writable_roots
    assert roots[0] == os.path.realpath(str(tmp_path))
    assert len(roots) == 2  # workspace + per-call runtime dir
    assert call["roots_exist"] == (True, True)
    # Git protection targets the workspace roots only — never the runtime dir,
    # whose redirected cache legitimately holds git clones from build tools.
    assert call["spec"].git_protected_roots == (os.path.realpath(str(tmp_path)),)
    assert call["spec"].readonly_subpaths == ()  # no repo in this workspace


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_bash_sandbox_background_wraps_after_task_dir_exists(monkeypatch, tmp_path):
    backend = _RecordingBackend()
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", backend)
    bash_server.configure(mode="sandbox", workspace=[str(tmp_path)])

    started = bash_server.bash("echo bg-ok", "sandbox background wrap test", run_in_background=True)

    assert "started background task" in started
    match = re.search(r"started background task '([0-9a-f]+)'", started)
    assert match is not None
    task_id = match.group(1)
    try:
        assert len(backend.calls) == 1
        call = backend.calls[0]
        roots = call["spec"].writable_roots
        assert roots[0] == os.path.realpath(str(tmp_path))
        assert len(roots) == 2  # workspace + task dir
        assert call["roots_exist"] == (True, True)
        assert call["spec"].git_protected_roots == (os.path.realpath(str(tmp_path)),)
        task = bash_server._background_tasks[task_id]
        assert os.path.realpath(task.task_dir) == roots[1]
    finally:
        for _ in range(50):
            if "killed" in bash_server.bash_kill(task_id) or task_id not in bash_server._background_tasks:
                break
            time.sleep(0.1)


def test_apply_config_does_not_leave_half_configured_sandbox_state(monkeypatch, tmp_path):
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", None)
    state = bash_server._ExecutionState(mode="host", workspace=[str(tmp_path)])

    with pytest.raises(RuntimeError):
        bash_server._apply_config(state, mode="sandbox", workspace=[str(tmp_path)])

    # Failed validation must not mutate state into an unusable sandbox mode.
    assert state.mode == "host"


def test_bash_refuses_sandbox_without_backend_even_if_state_inconsistent(monkeypatch, tmp_path):
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", None)
    # Force an inconsistent state directly, bypassing _apply_config's guard.
    state = bash_server._ExecutionState(mode="sandbox", workspace=[str(tmp_path)])

    def guarded_bash():
        return bash_server.bash("echo should-not-run", "fail-closed backstop check")

    token = bash_server._state_var.set(state)
    try:
        result = guarded_bash()
    finally:
        bash_server._state_var.reset(token)

    assert "requires an OS sandbox backend" in result


def test_bash_reports_missing_workspace_configuration():
    state = bash_server._ExecutionState()

    def unconfigured_bash():
        return bash_server.bash("echo ok", "unconfigured state check")

    token = bash_server._state_var.set(state)
    try:
        result = unconfigured_bash()
    finally:
        bash_server._state_var.reset(token)

    assert result == "Error: execution tools are not configured with a workspace"


# --- real sandboxed execution (platform-gated) -------------------------------

_BACKEND = select_backend()
requires_sandbox = pytest.mark.skipif(_BACKEND is None, reason="no OS sandbox backend available on this host")


def _text(result) -> str:
    # bash returns a ToolResult (instead of a plain string) when a sandboxed
    # failure matches the write-denial signatures; normalize for assertions.
    return result if isinstance(result, str) else result.text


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


# --- git metadata read-only overlay ------------------------------------------

requires_git = pytest.mark.skipif(__import__("shutil").which("git") is None, reason="git not installed")

def test_sbpl_regex_quote_escapes_metacharacters():
    assert _sbpl_regex_quote("a+b (c).x") == "a\\+b \\(c\\)\\.x"
    assert _sbpl_regex_quote("plain/path") == "plain/path"
    # A double quote would terminate the SBPL #"..." literal — unquotable.
    assert _sbpl_regex_quote('we"ird') is None


def test_seatbelt_profile_denies_git_metadata_after_workspace_allow(tmp_path):
    ws = tmp_path / "ws"
    (ws / ".git").mkdir(parents=True)
    real_ws = os.path.realpath(str(ws))
    real_git = os.path.realpath(str(ws / ".git"))
    spec = SandboxSpec(
        writable_roots=(str(ws),),
        readonly_subpaths=(str(ws / ".git"),),
        git_protected_roots=(str(ws),),
    )
    profile = shlex.split(SeatbeltBackend().wrap_command("echo hi", spec))[2]

    # SBPL is last-match-wins: the git deny must come after the workspace allow
    # (or the allow would win), and the /dev tail stays last.
    allow_pos = profile.index(f"(allow file-write* (subpath {_sbpl_quote(real_ws)})")
    deny_pos = profile.index(f"(subpath {_sbpl_quote(real_git)})")
    regex_pos = profile.index(f'(regex #"^{_sbpl_regex_quote(real_ws)}(/.*)?/\\.git(/|$)")')
    dev_pos = profile.index('(allow file-write-data (literal "/dev/null")')
    assert allow_pos < deny_pos < dev_pos
    assert allow_pos < regex_pos < dev_pos


def test_seatbelt_profile_without_git_fields_has_no_extra_deny(tmp_path):
    # Empty new fields must keep the probe profile shape: exactly the one
    # baseline (deny file-write*) and only the /dev/tty regex.
    spec = SandboxSpec(writable_roots=(str(tmp_path),))
    profile = shlex.split(SeatbeltBackend().wrap_command("echo hi", spec))[2]

    assert profile.count("(deny file-write*") == 1
    assert profile.count("(regex #") == 1  # the /dev/tty allowance


def test_seatbelt_profile_skips_regex_for_unquotable_root_keeps_subpath_deny(tmp_path):
    weird = str(tmp_path / 'we"ird')
    git_path = os.path.join(weird, ".git")
    spec = SandboxSpec(
        writable_roots=(weird,),
        readonly_subpaths=(git_path,),
        git_protected_roots=(weird,),
    )
    profile = shlex.split(SeatbeltBackend().wrap_command("echo hi", spec))[2]

    assert profile.count("(regex #") == 1  # only /dev/tty — no git regex for this root
    assert f"(subpath {_sbpl_quote(os.path.realpath(git_path))})" in profile


def test_bwrap_ro_binds_git_metadata_after_writable_binds(tmp_path):
    ws = tmp_path / "ws"
    (ws / ".git").mkdir(parents=True)
    real_git = os.path.realpath(str(ws / ".git"))
    spec = SandboxSpec(
        writable_roots=(str(ws),),
        readonly_subpaths=(str(ws / ".git"),),
        git_protected_roots=(str(ws),),
    )
    argv = shlex.split(BwrapBackend().wrap_command("echo hi", spec))

    joined = " ".join(argv)
    assert f"--ro-bind {real_git} {real_git}" in joined
    # Later mounts win: the git ro-bind must come after every writable bind
    # (including /tmp), or the writable bind would re-expose it.
    last_bind = max(i for i, a in enumerate(argv) if a == "--bind")
    git_bind = argv.index("--ro-bind", 4)  # skip the rootfs --ro-bind / /
    assert argv[git_bind + 1 : git_bind + 3] == [real_git, real_git]
    assert git_bind > last_bind


def test_bwrap_skips_missing_readonly_paths_and_binds_pointer_files(tmp_path):
    wt = tmp_path / "wt"
    wt.mkdir()
    pointer = wt / ".git"
    pointer.write_text("gitdir: /nonexistent\n", encoding="utf-8")
    spec = SandboxSpec(
        writable_roots=(str(wt),),
        readonly_subpaths=(str(pointer), str(tmp_path / "vanished")),
    )
    argv = shlex.split(BwrapBackend().wrap_command("echo hi", spec))

    joined = " ".join(argv)
    real_pointer = os.path.realpath(str(pointer))
    assert f"--ro-bind {real_pointer} {real_pointer}" in joined  # files bind too
    assert str(tmp_path / "vanished") not in joined  # missing source would fail the whole command


def test_sandbox_spec_discovers_git_metadata_for_protected_roots(monkeypatch, tmp_path):
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", _RecordingBackend())
    ws = tmp_path / "ws"
    (ws / ".git").mkdir(parents=True)
    runtime = tmp_path / "rt"
    runtime.mkdir()

    spec = bash_server._sandbox_spec(True, (str(ws), str(runtime)), (str(ws),))

    assert spec is not None
    assert spec.readonly_subpaths == (os.path.realpath(str(ws / ".git")),)
    # Protected roots are the workspace only — the runtime dir stays out so its
    # redirected cache can hold git clones from build tools.
    assert spec.git_protected_roots == (os.path.realpath(str(ws)),)


# --- real sandboxed git execution (platform- and git-gated) -------------------


def _make_repo(path):
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    subprocess.run(["git", "init", "-q", str(path)], check=True, env=env)
    (path / "f.txt").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "f.txt"], check=True, env=env)
    subprocess.run(
        ["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"],
        check=True,
        env=env,
    )
    return env


def _commit_count(path, env):
    out = subprocess.run(
        ["git", "-C", str(path), "rev-list", "--count", "HEAD"],
        check=True,
        env=env,
        capture_output=True,
        text=True,
    )
    return int(out.stdout.strip())


@requires_sandbox
@requires_git
def test_sandbox_git_reads_work_with_readonly_metadata(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _make_repo(workspace)
    bash_server.configure(mode="sandbox", workspace=[str(workspace)])

    result = bash_server.bash("git status --porcelain && git log --oneline && git diff", "sandbox git read test")

    assert "[exit code: 0]" in result
    assert "index.lock" not in result  # GIT_OPTIONAL_LOCKS=0 keeps reads quiet


@requires_sandbox
@requires_git
def test_sandbox_denies_git_config_write(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _make_repo(workspace)
    before = (workspace / ".git" / "config").read_text(encoding="utf-8")
    bash_server.configure(mode="sandbox", workspace=[str(workspace)])

    result = bash_server.bash("echo '[x]' >> .git/config", "sandbox .git write test")

    assert "[exit code: 0]" not in _text(result)
    assert (workspace / ".git" / "config").read_text(encoding="utf-8") == before


@requires_sandbox
@requires_git
def test_sandbox_denies_git_commit_but_working_tree_stays_writable(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    env = _make_repo(workspace)
    bash_server.configure(mode="sandbox", workspace=[str(workspace)])

    # Working tree write succeeds; the commit (which locks .git/index) fails.
    result = bash_server.bash(
        "echo change >> f.txt && git -c user.name=t -c user.email=t@t commit -am x",
        "sandbox git commit test",
    )

    assert "[exit code: 0]" not in _text(result)
    assert (workspace / "f.txt").read_text(encoding="utf-8").endswith("change\n")
    assert _commit_count(workspace, env) == 1


@requires_sandbox
@requires_git
def test_sandbox_false_escape_allows_git_state_change(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    env = _make_repo(workspace)
    bash_server.configure(mode="sandbox", workspace=[str(workspace)])
    try:
        result = bash_server.bash(
            "echo change >> f.txt && git -c user.name=t -c user.email=t@t commit -am x",
            "sandbox=false git commit test",
            sandbox=False,
        )
        assert "[exit code: 0]" in result
        assert _commit_count(workspace, env) == 2
    finally:
        bash_server.configure(mode="host", workspace=[str(workspace)])


@requires_sandbox
@requires_git
def test_sandbox_git_init_platform_divergence(tmp_path):
    # macOS: the structural Seatbelt regex denies creating .git anywhere under
    # the workspace, so git init fails in-sandbox. Linux (bwrap) can only
    # ro-bind discovered paths, so a NEW repo succeeds — the documented
    # residual. Pinning both keeps the divergence a deliberate test-visible
    # contract instead of a silent behavior drift.
    workspace = tmp_path / "ws"
    workspace.mkdir()
    bash_server.configure(mode="sandbox", workspace=[str(workspace)])

    result = bash_server.bash("git init -q fresh", "sandbox git init divergence test")

    if sys.platform == "darwin":
        assert "[exit code: 0]" not in _text(result)
        assert not (workspace / "fresh" / ".git").exists()
    else:
        assert "[exit code: 0]" in _text(result)
        assert (workspace / "fresh" / ".git").is_dir()


# --- symlinked .git fail-closed guard ----------------------------------------


class _SymlinkProtectingBackend(_RecordingBackend):
    protects_git_symlink = True


class _SymlinkBlindBackend(_RecordingBackend):
    protects_git_symlink = False


def _symlinked_git_workspace(tmp_path, create_symlink):
    ws = tmp_path / "ws"
    (ws / "metadata" / "hooks").mkdir(parents=True)
    create_symlink(ws / ".git", "metadata", target_is_directory=True)
    return ws


def test_backend_symlink_protection_contract():
    # Seatbelt verified on-host (regex denies unlink/recreate of the link,
    # subpath deny covers content); bwrap structurally cannot protect a
    # symlink inode. Pinning both keeps the facade guard honest.
    assert SeatbeltBackend.protects_git_symlink is True
    assert BwrapBackend.protects_git_symlink is False


def test_bash_refuses_sandbox_on_symlinked_git_without_backend_protection(
    monkeypatch, tmp_path, create_symlink
):
    backend = _SymlinkBlindBackend()
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", backend)
    ws = _symlinked_git_workspace(tmp_path, create_symlink)
    bash_server.configure(mode="sandbox", workspace=[str(ws)])

    result = bash_server.bash("echo should-not-run", "symlink guard test")

    assert "is a symlink" in result
    assert "sandbox=false" in result
    assert backend.calls == []  # refused before any wrap/execution


def test_bash_symlink_guard_also_covers_background(monkeypatch, tmp_path, create_symlink):
    backend = _SymlinkBlindBackend()
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", backend)
    ws = _symlinked_git_workspace(tmp_path, create_symlink)
    bash_server.configure(mode="sandbox", workspace=[str(ws)])

    result = bash_server.bash("echo bg", "symlink guard background test", run_in_background=True)

    assert "is a symlink" in result
    assert "started background task" not in result
    assert backend.calls == []


def test_bash_symlink_guard_fails_closed_for_backend_without_capability(
    monkeypatch, tmp_path, create_symlink
):
    # A backend that never declared the attribute must be treated as unable to
    # protect the link (fail-closed default for future backends).
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", _FakeBackend("mystery", available=True))
    ws = _symlinked_git_workspace(tmp_path, create_symlink)
    bash_server.configure(mode="sandbox", workspace=[str(ws)])

    result = bash_server.bash("echo should-not-run", "symlink guard capability default test")

    assert "is a symlink" in result


def test_bash_runs_on_symlinked_git_with_protecting_backend(monkeypatch, tmp_path, create_symlink):
    backend = _SymlinkProtectingBackend()
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", backend)
    ws = _symlinked_git_workspace(tmp_path, create_symlink)
    bash_server.configure(mode="sandbox", workspace=[str(ws)])
    monkeypatch.setattr(bash_server.subprocess, "Popen", lambda *args, **kwargs: _CompletedFakeProc())

    result = bash_server.bash("echo ok", "symlink protected backend test")

    assert "[exit code: 0]" in result
    assert len(backend.calls) == 1


def test_bash_symlink_guard_ignores_regular_git_dir(monkeypatch, tmp_path):
    backend = _SymlinkBlindBackend()
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", backend)
    ws = tmp_path / "ws"
    (ws / ".git").mkdir(parents=True)
    bash_server.configure(mode="sandbox", workspace=[str(ws)])
    monkeypatch.setattr(bash_server.subprocess, "Popen", lambda *args, **kwargs: _CompletedFakeProc())

    result = bash_server.bash("echo ok", "regular .git no-guard test")

    assert "[exit code: 0]" in result


@requires_sandbox
@pytest.mark.skipif(sys.platform != "darwin", reason="Seatbelt symlink protection is macOS-specific")
def test_sandbox_seatbelt_protects_symlinked_git(tmp_path, create_symlink):
    # The capability Seatbelt opts into: content writes through and around the
    # link are denied, and the link inode itself can be neither removed nor
    # replaced (structural regex).
    ws = _symlinked_git_workspace(tmp_path, create_symlink)
    bash_server.configure(mode="sandbox", workspace=[str(ws)])

    result = bash_server.bash("echo x > .git/hooks/pre-commit", "symlink content write test")
    assert "[exit code: 0]" not in _text(result)
    assert not (ws / "metadata" / "hooks" / "pre-commit").exists()

    result = bash_server.bash("echo x > metadata/hooks/pre-commit", "symlink target write test")
    assert "[exit code: 0]" not in _text(result)

    result = bash_server.bash("rm .git", "symlink unlink test")
    assert "[exit code: 0]" not in _text(result)
    assert (ws / ".git").is_symlink()


# --- user-configured extra writable roots ------------------------------------


from austere.core.tools.implementations.shell.writable_paths import (  # noqa: E402
    normalize_extra_writable_roots,
)


def test_normalize_extra_writable_roots_normalizes_and_dedupes(tmp_path, create_symlink):
    extra = tmp_path / "extra"
    extra.mkdir()
    link = tmp_path / "link"
    create_symlink(link, extra, target_is_directory=True)

    roots = normalize_extra_writable_roots(
        [str(extra), str(link), str(extra)],
        workspace=[str(tmp_path / "ws")],
        home=str(tmp_path / "home"),
    )

    assert roots == (os.path.realpath(str(extra)),)


def test_normalize_extra_writable_roots_expands_tilde(monkeypatch, tmp_path):
    home = tmp_path / "home"
    (home / "proj").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))

    roots = normalize_extra_writable_roots(["~/proj"], workspace=[str(tmp_path / "ws")])

    assert roots == (os.path.realpath(str(home / "proj")),)


def test_normalize_extra_writable_roots_drops_workspace_duplicates(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()

    roots = normalize_extra_writable_roots([str(ws)], workspace=[str(ws)], home=str(tmp_path / "home"))

    assert roots == ()


@pytest.mark.parametrize("missing", ["missing-dir", "file.txt"])
def test_normalize_extra_writable_roots_rejects_missing_or_file(tmp_path, missing):
    (tmp_path / "file.txt").write_text("x", encoding="utf-8")

    with pytest.raises(ValueError, match="not an existing directory"):
        normalize_extra_writable_roots(
            [str(tmp_path / missing)],
            workspace=[str(tmp_path)],
            home=str(tmp_path / "home"),
        )


def test_normalize_extra_writable_roots_rejects_slash_home_and_ancestors(tmp_path):
    home = tmp_path / "users" / "someone"
    home.mkdir(parents=True)

    with pytest.raises(ValueError, match="resolves to '/'"):
        normalize_extra_writable_roots(["/"], workspace=[str(tmp_path)], home=str(home))
    with pytest.raises(ValueError, match="home directory"):
        normalize_extra_writable_roots([str(home)], workspace=[str(tmp_path)], home=str(home))
    with pytest.raises(ValueError, match="ancestor of the home directory"):
        normalize_extra_writable_roots([str(tmp_path / "users")], workspace=[str(tmp_path)], home=str(home))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX /etc path semantics")
def test_normalize_extra_writable_roots_rejects_etc(tmp_path):
    with pytest.raises(ValueError, match="refusing"):
        normalize_extra_writable_roots(["/etc"], workspace=[str(tmp_path)], home=str(tmp_path / "home"))


def test_normalize_extra_writable_roots_rejects_credential_dirs(tmp_path):
    home = tmp_path / "home"
    for name in (".ssh", ".aws", ".gnupg"):
        (home / name / "sub").mkdir(parents=True)

    for name in (".ssh", ".aws", ".gnupg"):
        with pytest.raises(ValueError, match="credential directory"):
            normalize_extra_writable_roots([str(home / name)], workspace=[str(tmp_path)], home=str(home))
        with pytest.raises(ValueError, match="credential directory"):
            normalize_extra_writable_roots([str(home / name / "sub")], workspace=[str(tmp_path)], home=str(home))


def test_normalize_extra_writable_roots_rejects_symlink_into_denied_target(tmp_path, create_symlink):
    # realpath normalization: a symlink pointing at a denied target must not
    # smuggle it past the deny-list.
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    link = tmp_path / "innocent"
    create_symlink(link, home / ".ssh", target_is_directory=True)

    with pytest.raises(ValueError, match="credential directory"):
        normalize_extra_writable_roots([str(link)], workspace=[str(tmp_path)], home=str(home))


def test_normalize_extra_writable_roots_rejects_case_insensitive_alias(tmp_path):
    # On a case-insensitive filesystem `~/.SSH` names the same inode as
    # `~/.ssh`; a case-sensitive string compare would wave it past the
    # deny-list, so comparison must be filesystem-identity aware.
    home = tmp_path / "home"
    ssh = home / ".ssh"
    ssh.mkdir(parents=True)
    upper = home / ".SSH"
    case_insensitive = upper.exists() and os.path.samefile(str(ssh), str(upper))
    if not case_insensitive:
        pytest.skip("case-sensitive filesystem: `.SSH` is a distinct directory")

    with pytest.raises(ValueError, match="credential directory"):
        normalize_extra_writable_roots([str(upper)], workspace=[str(tmp_path)], home=str(home))
    # An upper-cased HOME spelling is the same directory too.
    with pytest.raises(ValueError, match="home directory"):
        normalize_extra_writable_roots([str(home).upper()], workspace=[str(tmp_path)], home=str(home))


@pytest.mark.skipif(
    os.path.realpath("/etc") == "/etc",
    reason="/etc has no intermediate ancestor on this filesystem (no realpath indirection)",
)
def test_normalize_extra_writable_roots_rejects_ancestor_of_etc(tmp_path):
    # macOS: /etc -> /private/etc, so opening `/private` would open /etc. The
    # deny-list refuses an ancestor whose subtree contains a sensitive dir, not
    # only the sensitive dir itself and its descendants. HOME is placed off the
    # /etc-ancestor tree so the HOME-ancestor rule doesn't mask this.
    etc_ancestor = os.path.dirname(os.path.realpath("/etc"))

    with pytest.raises(ValueError, match="refusing"):
        normalize_extra_writable_roots(
            [etc_ancestor], workspace=[str(tmp_path)], home="/nonexistent-home-for-etc-test"
        )


def test_normalize_extra_writable_roots_rejects_writable_scratch_parent(tmp_path):
    # TOCTOU: a root whose parent is a writable scratch area could be unlinked
    # and replaced with a symlink to / at runtime, widening the sandbox on the
    # next command without sandbox=false.
    home = tmp_path / "home"
    home.mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    root = scratch / "shared"
    root.mkdir()

    with pytest.raises(ValueError, match="sandbox-writable parent"):
        normalize_extra_writable_roots(
            [str(root)], workspace=[str(tmp_path / "ws")], home=str(home), writable_areas=[str(scratch)]
        )


def test_normalize_extra_writable_roots_rejects_workspace_child_parent(tmp_path):
    # A workspace subdirectory has a writable parent (the workspace itself);
    # it is also redundant (already writable), so refuse it.
    ws = tmp_path / "ws"
    ws.mkdir()
    root = ws / "sub"
    root.mkdir()

    with pytest.raises(ValueError, match="sandbox-writable parent"):
        normalize_extra_writable_roots([str(root)], workspace=[str(ws)], home=str(tmp_path / "home"))


def test_normalize_extra_writable_roots_rejects_nested_extra_roots(tmp_path):
    # Two extra roots where one is the other's parent: each passes the deny-list
    # in isolation, but opening the parent makes the child's parent writable, so
    # the child is replaceable at runtime. The cross-root check must catch it.
    home = tmp_path / "home"
    home.mkdir()
    readonly_area = tmp_path / "opt"
    cache = readonly_area / "cache"
    sub = cache / "sub"
    sub.mkdir(parents=True)

    with pytest.raises(ValueError, match="sandbox-writable parent"):
        normalize_extra_writable_roots(
            [str(cache), str(sub)], workspace=[str(tmp_path / "ws")], home=str(home), writable_areas=[]
        )


def test_normalize_extra_writable_roots_rejects_root_containing_workspace(tmp_path):
    # An extra root that CONTAINS a workspace root makes that workspace's parent
    # writable, so the workspace itself becomes replaceable at runtime.
    home = tmp_path / "home"
    home.mkdir()
    area = tmp_path / "opt" / "area"
    proj = area / "proj"
    proj.mkdir(parents=True)

    with pytest.raises(ValueError, match="contains workspace root"):
        normalize_extra_writable_roots([str(area)], workspace=[str(proj)], home=str(home), writable_areas=[])


def test_normalize_extra_writable_roots_accepts_independent_readonly_parent_roots(tmp_path):
    # Multiple roots that are neither nested nor scratch/workspace children all
    # pass — the cross-root check must not over-reject unrelated roots.
    home = tmp_path / "home"
    home.mkdir()
    a = tmp_path / "opt_a" / "cache"
    b = tmp_path / "opt_b" / "cache"
    a.mkdir(parents=True)
    b.mkdir(parents=True)

    roots = normalize_extra_writable_roots(
        [str(a), str(b)], workspace=[str(tmp_path / "ws")], home=str(home), writable_areas=[]
    )

    assert set(roots) == {os.path.realpath(str(a)), os.path.realpath(str(b))}


def test_normalize_extra_writable_roots_accepts_readonly_parent(tmp_path):
    # The meaningful case: a root whose parent is NOT a writable area (e.g.
    # ~/.gradle, /opt/cache) cannot be replaced in place, so it passes.
    home = tmp_path / "home"
    home.mkdir()
    readonly_area = tmp_path / "opt"
    root = readonly_area / "cache"
    root.mkdir(parents=True)

    roots = normalize_extra_writable_roots(
        [str(root)], workspace=[str(tmp_path / "ws")], home=str(home), writable_areas=[]
    )

    assert roots == (os.path.realpath(str(root)),)


def test_apply_config_rejects_extra_writable_under_scratch(monkeypatch, tmp_path):
    # End-to-end: configure() feeds the real scratch areas to the validator, so
    # a root whose parent is a scratch dir is refused fail-closed at startup.
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", _RecordingBackend())
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(bash_server, "_sandbox_scratch_areas", lambda: (str(scratch),))
    root = scratch / "shared"
    root.mkdir()
    ws = tmp_path / "ws"
    ws.mkdir()
    state = bash_server._ExecutionState(mode="host", workspace=[str(ws)])

    with pytest.raises(ValueError, match="sandbox-writable parent"):
        bash_server._apply_config(state, mode="sandbox", workspace=[str(ws)], sandbox_writable=[str(root)])

    assert state.mode == "host"  # fail-closed, no half-apply


def test_apply_config_rejects_invalid_extra_writable_without_half_applying(monkeypatch, tmp_path):
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", _RecordingBackend())
    state = bash_server._ExecutionState(mode="host", workspace=[str(tmp_path)])

    with pytest.raises(ValueError, match="not an existing directory"):
        bash_server._apply_config(
            state,
            mode="sandbox",
            workspace=[str(tmp_path)],
            sandbox_writable=[str(tmp_path / "missing")],
        )

    assert state.mode == "host"
    assert state.sandbox_writable == []


def test_apply_config_host_mode_ignores_extra_writable(monkeypatch, tmp_path):
    state = bash_server._ExecutionState()

    # Host mode: entries are neither validated (missing dir is fine) nor kept.
    bash_server._apply_config(
        state,
        mode="host",
        workspace=[str(tmp_path)],
        sandbox_writable=[str(tmp_path / "missing")],
    )

    assert state.sandbox_writable == []


def test_bash_sandbox_mode_includes_extra_writable_roots_in_spec(monkeypatch, tmp_path):
    class FakeProc:
        pid = 123
        returncode = 0

        def wait(self, timeout=None):
            return 0

    backend = _RecordingBackend()
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", backend)
    # This test covers spec assembly, not the parent-writability (TOCTOU) check;
    # tmp_path lives under the real Darwin scratch dir, so neutralize scratch.
    monkeypatch.setattr(bash_server, "_sandbox_scratch_areas", lambda: ())
    extra = tmp_path / "extra"
    (extra / ".git").mkdir(parents=True)
    ws = tmp_path / "ws"
    ws.mkdir()
    bash_server.configure(mode="sandbox", workspace=[str(ws)], sandbox_writable=[str(extra)])
    monkeypatch.setattr(bash_server.subprocess, "Popen", lambda *a, **k: FakeProc())

    result = bash_server.bash("echo ok", "extra writable spec test")

    assert "[exit code: 0]" in result
    spec = backend.calls[0]["spec"]
    extra_real = os.path.realpath(str(extra))
    ws_real = os.path.realpath(str(ws))
    assert spec.writable_roots[:2] == (ws_real, extra_real)
    assert len(spec.writable_roots) == 3  # + per-call runtime dir
    # Extra roots are treated like workspace roots: git-protected, and their
    # discovered git metadata is read-only.
    assert spec.git_protected_roots == (ws_real, extra_real)
    assert os.path.realpath(str(extra / ".git")) in spec.readonly_subpaths


def test_bash_symlink_guard_covers_extra_writable_roots(monkeypatch, tmp_path, create_symlink):
    backend = _SymlinkBlindBackend()
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", backend)
    # Neutralize scratch so the extra root (under tmp_path / Darwin scratch)
    # isn't refused for a writable parent before the symlink guard runs. The
    # extra root is a directory DISTINCT from the workspace so it survives the
    # workspace-dedup and actually exercises the extra-root guard path.
    monkeypatch.setattr(bash_server, "_sandbox_scratch_areas", lambda: ())
    ws = tmp_path / "ws"
    ws.mkdir()
    extra = _symlinked_git_workspace(tmp_path / "extra_area", create_symlink)
    bash_server.configure(mode="sandbox", workspace=[str(ws)], sandbox_writable=[str(extra)])

    result = bash_server.bash("echo should-not-run", "extra root symlink guard test")

    assert "is a symlink" in result
    assert backend.calls == []


def _non_scratch_host_dir():
    """A host dir the test user can write to that the sandbox denies by default.

    tmp_path and the conftest-isolated HOME both live under the always-writable
    scratch dirs, so a genuine widening test needs a location outside them.
    """
    if sys.platform == "darwin" and os.path.isdir("/Users/Shared") and os.access("/Users/Shared", os.W_OK):
        return "/Users/Shared"
    import pwd

    real_home = pwd.getpwuid(os.getuid()).pw_dir
    if os.path.isdir(real_home) and os.access(real_home, os.W_OK):
        return real_home
    return None


@requires_sandbox
def test_sandbox_extra_writable_root_is_writable_but_git_protected(tmp_path):
    import shutil as _shutil
    import tempfile as _tempfile

    host_dir = _non_scratch_host_dir()
    if host_dir is None:
        pytest.skip("no non-scratch writable host dir available")
    ws = tmp_path / "ws"
    ws.mkdir()
    extra = _tempfile.mkdtemp(prefix=".austere_sbx_extra_", dir=host_dir)
    try:
        os.makedirs(os.path.join(extra, ".git"))
        bash_server.configure(mode="sandbox", workspace=[str(ws)], sandbox_writable=[extra])

        # Writable ONLY because configured: extra's parent is sandbox-denied.
        result = bash_server.bash(
            f"echo data > {shlex.quote(extra)}/out.txt",
            "extra root write test",
        )
        assert "[exit code: 0]" in result
        with open(os.path.join(extra, "out.txt"), encoding="utf-8") as f:
            assert f.read().strip() == "data"

        # Git metadata inside the extra root stays read-only (workspace-root
        # treatment).
        result = bash_server.bash(
            f"echo x > {shlex.quote(extra)}/.git/config",
            "extra root git write test",
        )
        assert "[exit code: 0]" not in _text(result)
        assert not os.path.exists(os.path.join(extra, ".git", "config"))

        # A sibling next to the extra root stays denied: the widening is
        # exactly the configured root, nothing else.
        sibling = os.path.join(host_dir, f".austere_sbx_denied_{os.getpid()}.txt")
        try:
            result = bash_server.bash(
                f"echo x > {shlex.quote(sibling)}",
                "non-writable sibling test",
            )
            assert "[exit code: 0]" not in _text(result)
            assert not os.path.exists(sibling)
        finally:
            if os.path.exists(sibling):
                os.remove(sibling)
    finally:
        _shutil.rmtree(extra, ignore_errors=True)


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
