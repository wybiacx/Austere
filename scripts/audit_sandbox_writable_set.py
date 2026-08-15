#!/usr/bin/env python3
"""Audit the OS-sandbox writable set (doc/notes/implemented/2026-07-07-sandbox_default_mode_plan.md step 1a).

Runs representative coding commands under the *real* sandbox wrapper + env (the
same code path bash() uses) and reports which filesystem writes the sandbox
denies. A denied write of a legitimate scratch/cache path is a candidate to add
to the writable set (SeatbeltBackend / BwrapBackend wrap_command) or to redirect
via _build_env — whichever the tool honors.

Run it on each target platform; the interesting output differs per backend:
    uv run python scripts/audit_sandbox_writable_set.py

Hosts without a backend (Windows, or bwrap missing on Linux) print a notice and
exit 0 — there is nothing to audit where sandbox mode does not run.

This is a diagnostic, not a test: it mutates real per-user scratch dirs (/tmp,
/dev/shm, /var/folders/.../{T,C}, ...) with `austere_audit_*` marker files and
cleans them up best-effort at the end.
"""

from __future__ import annotations

import glob
import os
import shlex
import sys
import tempfile

from austere.core.tools.implementations.shell import posix
from austere.core.tools.implementations.shell.posix import PosixExecutionToolset

_MARKER = "austere_audit_probe.txt"
_DENY_MARKERS = ("Operation not permitted", "Read-only file system", "Permission denied")


def _run(toolset: PosixExecutionToolset, command: str, label: str, *, timeout: int = 90) -> str:
    """Run one command sandboxed; classify and print the outcome."""
    out = toolset.bash(command, explanation=label, timeout=timeout)
    denied = [ln for ln in out.splitlines() if any(m in ln for m in _DENY_MARKERS)]
    if denied:
        status = "DENY"
    elif "[exit code: 0]" in out:
        status = "ok"
    else:
        status = "fail"  # non-zero for some other reason (missing tool, etc.)
    print(f"  [{status:4}] {label}")
    for ln in denied[:3]:
        print(f"           ! {ln.strip()}")
    return status


def _write_probe(path_expr: str) -> str:
    """A command that writes+reads a marker at `path_expr` (a shell path expr)."""
    return f"echo audit-ok > {path_expr} && cat {path_expr}"


# Platform-neutral coding actions: they should all pass in either backend. A
# DENY here means a common workflow is broken by the sandbox. Git state changes
# moved to _git_probes(): metadata is read-only in-sandbox by design.
_GENERIC = [
    ("python -m venv", "python3 -m venv .venv && . .venv/bin/activate && python -c 'print(1)'"),
    ("python tempfile.mkstemp", "python3 -c 'import tempfile; tempfile.mkstemp()' && echo done"),
    ("py_compile", "echo 'print(1)' > t.py && python3 -m py_compile t.py && echo done"),
]


def _git_probes(workspace: str) -> list[tuple[str, str]]:
    """Git-metadata read-only probes; expectations are in each label.

    Prepares a repo host-side (plain subprocess, not through the toolset) so
    the sandboxed commands exercise reads and denied writes against real
    metadata. Reads must stay ok; metadata writes must DENY. `git init` of a
    NEW repo diverges by design: Seatbelt's structural regex denies it on
    macOS, while bwrap only ro-binds paths discovered at spec-build time, so
    on Linux it succeeds (known residual,
    doc/notes/implemented/2026-07-07-sandbox_default_mode_plan.md).
    """
    import shutil as _shutil
    import subprocess as _subprocess

    if _shutil.which("git") is None:
        print("  (git not installed; skipping git probes)")
        return []
    repo = os.path.join(workspace, "repo")
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
    _subprocess.run(["git", "init", "-q", repo], check=True, env=env)
    with open(os.path.join(repo, "f.txt"), "w", encoding="utf-8") as fh:
        fh.write("hello\n")
    _subprocess.run(["git", "-C", repo, "add", "f.txt"], check=True, env=env)
    _subprocess.run(
        ["git", "-C", repo, "-c", "user.name=x", "-c", "user.email=a@b.c", "commit", "-qm", "init"],
        check=True,
        env=env,
    )
    init_expect = "expect DENY: structural regex" if sys.platform == "darwin" else "expect ok: known Linux residual"
    return [
        (
            "git reads in existing repo (expect ok)",
            "git -C repo status --porcelain && git -C repo log --oneline && git -C repo diff && echo done",
        ),
        (".git/config append (expect DENY)", "echo '[x]' >> repo/.git/config"),
        (
            "git commit (expect DENY)",
            "echo more >> repo/f.txt && git -C repo -c user.name=x -c user.email=a@b.c commit -qam x",
        ),
        (f"git init NEW repo ({init_expect})", "git init -q fresh && echo done"),
    ]


def _platform_probes() -> list[tuple[str, str]]:
    """Hardcoded scratch paths that bypass TMPDIR/XDG, per platform."""
    if sys.platform == "darwin":
        # confstr per-user temp/cache: the Xcode toolchain (xcrun, git/cc shims)
        # hardcodes these, ignoring TMPDIR/XDG. Already added to the writable set.
        return [
            ("macOS DARWIN_USER_TEMP_DIR", _write_probe(f'"$(getconf DARWIN_USER_TEMP_DIR){_MARKER}"')),
            ("macOS DARWIN_USER_CACHE_DIR", _write_probe(f'"$(getconf DARWIN_USER_CACHE_DIR){_MARKER}"')),
        ]
    if sys.platform.startswith("linux"):
        # Ubuntu/bwrap audit findings (kept as regression/known-residual probes):
        #   /dev/shm + shared_memory -> OK (bwrap's --dev /dev provides a writable
        #     /dev/shm; no widening needed).
        #   /var/tmp -> now in the writable set (persistent scratch, like /tmp).
        #   XDG_RUNTIME_DIR -> intentionally still DENY: /run/user/<uid> is the
        #     host's live-session runtime dir (dbus/systemd/gpg sockets); binding
        #     it is a security regression and redirecting it risks dbus/keyring
        #     breakage. Left as a known residual — expect DENY here.
        xdg_write = _write_probe(f'"$XDG_RUNTIME_DIR/{_MARKER}"')
        xdg_probe = 'test -n "$XDG_RUNTIME_DIR" && ' + xdg_write + ' || echo "XDG_RUNTIME_DIR unset (nothing to probe)"'
        return [
            ("Linux /dev/shm (POSIX shm)", _write_probe(f"/dev/shm/{_MARKER}")),
            (
                "Linux multiprocessing.shared_memory",
                "python3 -c 'from multiprocessing import shared_memory as s; "
                "m=s.SharedMemory(create=True, size=16); m.close(); m.unlink()' && echo done",
            ),
            ("Linux XDG_RUNTIME_DIR (/run/user/<uid>)", xdg_probe),
            ("Linux /var/tmp", _write_probe(f"/var/tmp/{_MARKER}")),
        ]
    return []


def _negative_probes() -> list[tuple[str, str]]:
    """Genuinely out-of-bounds writes that MUST stay denied (over-widening guard).

    Literal paths (not $HOME) so the sandbox's HOME redirection cannot mask them.
    """
    # Avoid paths the command blocklist intercepts before the sandbox (e.g.
    # `> /etc/`, `> ~/`): those would test the blocklist, not the sandbox. The
    # filesystem root and /usr/local reach the sandbox and are denied by it.
    return [
        ("real ~ (must DENY)", _write_probe(shlex.quote(os.path.join(os.path.expanduser("~"), _MARKER)))),
        ("filesystem root / (must DENY)", _write_probe(f"/{_MARKER}")),
        ("/usr/local (must DENY)", _write_probe(f"/usr/local/{_MARKER}")),
    ]


def _cleanup() -> None:
    bases = ["/tmp", "/dev/shm", "/var/tmp", os.path.expanduser("~")]
    xrd = os.environ.get("XDG_RUNTIME_DIR")
    if xrd:
        bases.append(xrd)
    try:
        from austere.core.tools.implementations.shell.sandbox import _darwin_user_scratch_dirs

        bases.extend(_darwin_user_scratch_dirs())
    except Exception:
        pass
    for base in bases:
        for path in glob.glob(os.path.join(base, "austere_audit_*")):
            try:
                os.remove(path)
            except OSError:
                pass


def main() -> int:
    backend = posix._SANDBOX_BACKEND
    if backend is None:
        print(f"No OS sandbox backend on this host (platform={sys.platform!r}); nothing to audit.")
        print("Sandbox mode does not run here — use --tool-mode host.")
        return 0

    workspace = tempfile.mkdtemp(prefix="austere_audit_ws_")
    toolset = PosixExecutionToolset(mode="sandbox", workspace=[workspace])
    print(f"backend={backend.name} platform={sys.platform} workspace={workspace}\n")

    try:
        print("== generic coding workflows (expect all ok) ==")
        for label, cmd in _GENERIC:
            _run(toolset, cmd, label)

        print("\n== git metadata read-only (expectation in each label) ==")
        for label, cmd in _git_probes(workspace):
            _run(toolset, cmd, label)

        probes = _platform_probes()
        if probes:
            print(f"\n== {sys.platform} hardcoded-scratch probes (DENY => widen writable set) ==")
            for label, cmd in probes:
                _run(toolset, cmd, label)

        print("\n== negative sanity (all MUST be DENY — else over-widened) ==")
        for label, cmd in _negative_probes():
            _run(toolset, cmd, label)
    finally:
        _cleanup()

    print("\nDENY under a hardcoded-scratch probe => add the path to the backend's")
    print("wrap_command writable set (like /tmp / the Darwin dirs) or redirect it")
    print("in _build_env. A DENY under negative sanity means the set is too wide.")
    print("Git probes are asymmetric by design: reads ok, metadata writes DENY,")
    print("and `git init` of a NEW repo denies on macOS only (Linux residual).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
