"""OS sandbox backends for POSIX shell execution.

Sandbox mode isolates filesystem writes only: the wrapped process may read the
whole filesystem but write only to `SandboxSpec.writable_roots` (workspace roots
plus the per-call runtime dir), `/tmp` and `/var/tmp` (shared scratch space many
programs hardcode instead of honoring TMPDIR), and — on macOS — the per-user
Darwin temp/cache dirs (`/var/folders/.../{T,C}`), which the Xcode toolchain
hardcodes via confstr and no env var can redirect. Network is NOT isolated — the process
shares the host network stack, so loopback (including host-side 127.0.0.1
services a coding agent needs to debug) and external hosts are both reachable.
Controlled network (a domain allowlist) is a separate, later piece; see
`doc/sandbox_default_mode_plan.md`. A backend either wraps the command string
(sandbox-exec, bwrap) or applies restrictions in the forked child via preexec
(a future Landlock backend). Both hooks always exist; wrapper backends leave
`preexec` a no-op and vice versa.

Git metadata is read-only inside the writable roots: `SandboxSpec.readonly_subpaths`
(discovered `.git` dirs, worktree pointer files, gitdirs, common dirs) is denied
by both backends, so the working tree stays writable while `.git/hooks`,
`.git/config`, refs, and history cannot be mutated in-sandbox — a sandboxed
write there would otherwise plant code the HOST executes on the user's next git
invocation. Git reads (status/log/diff) keep working; git state changes go
through the `sandbox=false` escape (DANGEROUS, human-approved) or host mode.
Coverage diverges by platform: Seatbelt additionally denies any-depth `.git`
path segments under `SandboxSpec.git_protected_roots` via regex (nested and
newly created repos included — `git init`/`git clone` into the workspace fails
in-sandbox on macOS), while bwrap can only ro-bind the paths discovered at
spec-build time (nested vendored repos and repos created inside the sandbox
are a documented Linux residual). A workspace root whose `.git` is a SYMLINK
is protectable only by a path-pattern backend (`protects_git_symlink`); the
POSIX facade refuses sandboxed execution on that layout otherwise instead of
silently leaving the link deletable-and-replaceable.

Selection is fail-closed: `select_backend()` returns None when no backend
passes its functional probe, and the POSIX facade refuses sandbox mode instead
of degrading to weaker isolation. Adding a backend: implement the
`SandboxBackend` protocol and insert it into `_BACKEND_ORDER` — the facades
stay untouched.

Only the POSIX facade imports this module; Windows has no sandbox mode.
"""

from __future__ import annotations

import ctypes
import functools
import os
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

_PROBE_TIMEOUT_SECONDS = 5

# Darwin confstr keys for the per-user temp/cache dirs (<unistd.h>). The Xcode
# toolchain — xcrun, and the Apple git/cc/clang shims that invoke it — writes an
# `xcrun_db` cache under DARWIN_USER_TEMP_DIR via confstr, ignoring TMPDIR/XDG.
# So env redirection cannot reach it: the dirs must be writable or every
# toolchain invocation (git, cc, make calling cc, …) errors on the cache write.
_CS_DARWIN_USER_TEMP_DIR = 65537
_CS_DARWIN_USER_CACHE_DIR = 65538


@functools.lru_cache(maxsize=1)
def _darwin_user_scratch_dirs() -> tuple[str, ...]:
    """Resolved per-user temp+cache dirs (confstr), or () when unavailable.

    Process-stable, so computed once. Best-effort: any failure yields an empty
    tuple and the sandbox simply omits them (a toolchain command may then fail
    its cache write — the pre-fix behavior — but never crashes the wrapper).
    realpath is load-bearing: /var is a symlink into /private on macOS and
    Seatbelt matches the resolved path (same as the /tmp handling below).
    """
    try:
        libc = ctypes.CDLL("libc.dylib")
    except OSError:
        return ()
    libc.confstr.restype = ctypes.c_size_t
    libc.confstr.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_size_t]
    dirs: list[str] = []
    for key in (_CS_DARWIN_USER_TEMP_DIR, _CS_DARWIN_USER_CACHE_DIR):
        try:
            size = libc.confstr(key, None, 0)
            if size <= 0:
                continue
            buf = ctypes.create_string_buffer(size)
            libc.confstr(key, buf, size)
            path = buf.value.decode()
        except Exception:
            continue
        if path:
            dirs.append(os.path.realpath(path))
    return tuple(dict.fromkeys(dirs))


@dataclass(frozen=True)
class SandboxSpec:
    """Declarative description of what the sandboxed process may touch.

    Only filesystem writes are described today; network is not isolated in this
    layer (see module docstring). A network-policy field (domain allowlist) will
    be added when the controlled-network piece lands.
    """

    # Roots the sandboxed process may write to (workspace roots +
    # user-configured extra writable roots + runtime dir).
    writable_roots: tuple[str, ...] = ()
    # Paths (dirs or files) denied for writing even inside writable roots —
    # discovered git metadata: `.git` dirs, worktree pointer files, resolved
    # gitdirs and common dirs. Both backends consume this.
    readonly_subpaths: tuple[str, ...] = ()
    # Workspace-like roots ONLY: workspace roots plus user-configured extra
    # writable roots, never the per-call runtime dir (its redirected
    # XDG_CACHE_HOME legitimately holds git clones from build tools). Seatbelt
    # emits a structural any-depth `.git`-segment deny regex per root; bwrap
    # cannot express patterns and ignores this field (documented divergence).
    git_protected_roots: tuple[str, ...] = ()


@runtime_checkable
class SandboxBackend(Protocol):
    name: str
    # Whether the backend keeps its git-metadata guarantees when a workspace
    # root's `.git` is a SYMLINK. Bind-mount backends cannot (mounts follow the
    # link: the target gets protected but the link inode stays deletable and
    # replaceable, defeating the protection for that repo), so the facade fails
    # closed on that layout when this is False. Seatbelt's path regex denies
    # unlinking/recreating the link itself (verified on-host), so it opts in.
    protects_git_symlink: bool

    def available(self) -> bool:
        """Probe whether this backend can run on this host."""
        ...

    def wrap_command(self, command: str, spec: SandboxSpec) -> str:
        """Return the (possibly wrapped) shell command string."""
        ...

    def preexec(self, spec: SandboxSpec) -> None:
        """Apply in-process restrictions in the forked child."""
        ...


def _probe_wrapped_ok(backend: SandboxBackend) -> bool:
    """Execute the backend's real wrapper for a trivial command.

    `which` alone is not enough: sandbox-exec cannot apply a profile when the
    caller is already inside a Seatbelt sandbox (`sandbox_apply` returns
    Operation not permitted), and bwrap is routinely blocked by container
    seccomp or AppArmor userns policies even when installed. Probing the exact
    `wrap_command` output (empty spec) also covers capabilities a minimal probe
    would miss — mounting a fresh /proc is denied in many unprivileged
    containers. Fail-closed means those hosts must be rejected at configure
    time, not at the first real command.
    """
    try:
        completed = subprocess.run(
            ["bash", "-c", backend.wrap_command("true", SandboxSpec())],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=_PROBE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired, subprocess.SubprocessError):
        return False
    return completed.returncode == 0


def _sbpl_quote(path: str) -> str:
    return '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'


_SBPL_REGEX_METACHARS = "\\.^$*+?()[]{}|"


def _sbpl_regex_quote(path: str) -> str | None:
    """Escape a literal path for embedding in an SBPL `(regex #"...")` filter.

    Returns None when the path cannot be embedded safely (a `"` would terminate
    the #"..." literal and SBPL offers no escape for it inside regex literals);
    callers skip the regex for that root — the discovered `(subpath)` denies
    still protect its existing metadata.
    """
    if '"' in path:
        return None
    out: list[str] = []
    for ch in path:
        if ch in _SBPL_REGEX_METACHARS:
            out.append("\\")
        out.append(ch)
    return "".join(out)


class SeatbeltBackend:
    """macOS Seatbelt via `sandbox-exec` with a generated SBPL profile.

    Allow-default policy with targeted denies (the deny-default direction needs
    dozens of allowances for exec/dyld/mach and is impractical to maintain):
    all reads allowed, writes denied outside `spec.writable_roots`, `/tmp`,
    `/var/tmp`, and the per-user Darwin temp/cache dirs. Network is intentionally
    not restricted (see module docstring).
    """

    name = "seatbelt"
    # Verified on-host: the structural regex denies unlinking the `.git`
    # symlink itself and creating a replacement, and the discovered-target
    # subpath deny blocks content writes through and around the link.
    protects_git_symlink = True

    def __init__(self) -> None:
        self._probe: bool | None = None

    def available(self) -> bool:
        if sys.platform != "darwin" or shutil.which("sandbox-exec") is None:
            return False
        if self._probe is None:
            self._probe = _probe_wrapped_ok(self)
        return self._probe

    def wrap_command(self, command: str, spec: SandboxSpec) -> str:
        # realpath is load-bearing: /tmp and /var/folders are symlinks into
        # /private on macOS and Seatbelt matches the resolved path.
        roots = [os.path.realpath(root) for root in spec.writable_roots]
        # /tmp is shared scratch space many programs hardcode instead of
        # honoring TMPDIR. Allow it (resolves to /private/tmp on macOS) so the
        # sandbox is usable as a daily driver. This trades /tmp isolation — the
        # same level as the whole-filesystem read access already granted — for
        # compatibility. dict.fromkeys dedupes if a writable root already
        # covers it.
        # /var/tmp joins /tmp as shared scratch (persistent variant, same
        # isolation trade-off). The per-user Darwin temp/cache dirs
        # (/var/folders/.../{T,C}) also join: the Xcode toolchain hardcodes them
        # via confstr, bypassing our env redirection, so they must be writable
        # for git/cc/etc. to work at all.
        extra = [os.path.realpath("/tmp"), os.path.realpath("/var/tmp"), *_darwin_user_scratch_dirs()]
        roots = list(dict.fromkeys([*roots, *extra]))
        subpaths = " ".join(f"(subpath {_sbpl_quote(root)})" for root in roots)
        # Git metadata stays read-only inside the writable roots. SBPL is
        # last-match-wins, so these denies go AFTER the workspace allow:
        # discovered metadata paths as (subpath) filters, plus a structural
        # any-depth `.git`-segment regex per protected workspace root that also
        # covers nested and newly created repos (matches `.git` only as a whole
        # segment — `.gitignore`/`.github` stay writable working-tree content).
        git_denies: list[str] = []
        for path in dict.fromkeys(os.path.realpath(p) for p in spec.readonly_subpaths):
            git_denies.append(f"(subpath {_sbpl_quote(path)})")
        for root in dict.fromkeys(os.path.realpath(p) for p in spec.git_protected_roots):
            escaped = _sbpl_regex_quote(root)
            if escaped is not None:
                git_denies.append(f'(regex #"^{escaped}(/.*)?/\\.git(/|$)")')
        git_deny_rule = f"(deny file-write* {' '.join(git_denies)})" if git_denies else ""
        # Network is left at (allow default): a coding agent must reach host
        # 127.0.0.1 services (dev servers, DBs, proxies) to debug, and Seatbelt
        # cannot express "loopback only" without also blocking those. Controlled
        # network is a later, dedicated piece.
        profile = (
            "(version 1)"
            "(allow default)"
            "(deny file-write*)"
            f"(allow file-write* {subpaths})"
            f"{git_deny_rule}"
            '(allow file-write-data (literal "/dev/null") (literal "/dev/zero")'
            ' (literal "/dev/dtracehelper") (regex #"^/dev/tty"))'
        )
        return f"sandbox-exec -p {shlex.quote(profile)} bash -c {shlex.quote(command)}"

    def preexec(self, spec: SandboxSpec) -> None:
        return None


class BwrapBackend:
    """Linux bubblewrap: read-only rootfs with writable binds over the roots."""

    name = "bwrap"
    # Bind mounts follow symlinks: the ro-bind lands on the link's target, the
    # link inode itself stays in the writable workspace and can be removed and
    # replaced with a fresh writable `.git`. No bwrap primitive can protect a
    # symlink inode, so the facade fails closed on that layout.
    protects_git_symlink = False

    def __init__(self) -> None:
        self._probe: bool | None = None

    def available(self) -> bool:
        if not sys.platform.startswith("linux") or shutil.which("bwrap") is None:
            return False
        if self._probe is None:
            self._probe = _probe_wrapped_ok(self)
        return self._probe

    def wrap_command(self, command: str, spec: SandboxSpec) -> str:
        # No --unshare-net: the sandbox shares the host network namespace so a
        # coding agent can reach host 127.0.0.1 services (dev servers, DBs,
        # proxies). A new netns would isolate loopback into the command's own
        # namespace, breaking that. External traffic is therefore also open;
        # controlled network is a later, dedicated piece.
        argv = [
            "bwrap",
            "--ro-bind",
            "/",
            "/",
            "--dev",
            "/dev",
            "--proc",
            "/proc",
            "--die-with-parent",
            "--new-session",
        ]
        for root in spec.writable_roots:
            resolved = os.path.realpath(root)
            argv += ["--bind", resolved, resolved]
        # /tmp: shared scratch space many programs hardcode instead of honoring
        # TMPDIR; bind the real /tmp writable so the sandbox works as a daily
        # driver (same isolation trade-off as the Seatbelt backend).
        argv += ["--bind", "/tmp", "/tmp"]
        # /var/tmp: persistent shared scratch (same class as /tmp); some tools
        # hardcode it. Bind only when present so a container without it does not
        # fail every command on a missing bind source.
        if os.path.isdir("/var/tmp"):
            argv += ["--bind", "/var/tmp", "/var/tmp"]
        # Git metadata read-only overlay. Later mounts win, so these must come
        # after ALL writable binds (a gitdir under /tmp would otherwise be
        # re-opened writable by the /tmp bind above). Only existing paths: bwrap
        # fails the whole command on a missing bind source. Dirs and worktree
        # pointer files both bind. spec.git_protected_roots is not expressible
        # as bind mounts — nested/newly created repos are a documented Linux
        # residual (see module docstring).
        for path in dict.fromkeys(os.path.realpath(p) for p in spec.readonly_subpaths):
            if os.path.exists(path):
                argv += ["--ro-bind", path, path]
        argv += ["--", "bash", "-c", command]
        return shlex.join(argv)

    def preexec(self, spec: SandboxSpec) -> None:
        return None


SEATBELT = SeatbeltBackend()
BWRAP = BwrapBackend()

# Probe order for backend selection. Platform-conditional so a probe is never
# attempted on a foreign platform; future backends (e.g. Landlock) slot in
# here without touching the facades.
if sys.platform == "darwin":
    _BACKEND_ORDER: tuple[SandboxBackend, ...] = (SEATBELT,)
elif sys.platform.startswith("linux"):
    _BACKEND_ORDER = (BWRAP,)
else:
    _BACKEND_ORDER = ()


def select_backend() -> SandboxBackend | None:
    """Return the first available backend, or None when the host has none."""
    for backend in _BACKEND_ORDER:
        if backend.available():
            return backend
    return None
