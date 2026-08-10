from __future__ import annotations

import os
import shlex
import subprocess
import sys

import pytest

from austere.core.tools.implementations.shell import posix as bash_server
from austere.core.tools.implementations.shell.sandbox import (
    BwrapBackend,
    SandboxSpec,
    SeatbeltBackend,
    _sbpl_quote,
    _sbpl_regex_quote,
)
from tests.helpers.shell_sandbox import (
    _RecordingBackend,
    _text,
    requires_sandbox,
)


@pytest.fixture(autouse=True)
def reset_bash_server_state(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)
    yield
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)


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
