from __future__ import annotations

import os
import shlex
import sys

import pytest

from austere.core.tools.implementations.shell import posix as bash_server
from austere.core.tools.implementations.shell.writable_paths import (  # noqa: E402
    normalize_extra_writable_roots,
)
from tests.helpers.shell_sandbox import (
    _RecordingBackend,
    _SymlinkBlindBackend,
    _symlinked_git_workspace,
    _text,
    requires_sandbox,
)


@pytest.fixture(autouse=True)
def reset_bash_server_state(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)
    yield
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)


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
