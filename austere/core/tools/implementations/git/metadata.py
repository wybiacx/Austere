"""Discovery of git metadata paths (shared by the OS sandbox and fs risk layer).

Resolve-only, no tree scan: for each workspace root, only `<root>/.git` is
examined — a directory is the metadata itself; a file is a worktree/submodule
pointer whose `gitdir:` target (and that gitdir's `commondir`, for linked
worktrees) is followed. Nested vendored repos deeper in the tree are NOT
discovered — on macOS the Seatbelt structural regex covers them anyway; on
Linux they are a documented residual (see the shell sandbox module docstring).

Two consumers, one source of truth for "where does git actually keep its
metadata": the shell sandbox spec (`shell/posix._sandbox_spec`) turns the
discovered paths into OS-level write denies, and the filesystem risk resolver
(`filesystem/paths.is_git_metadata_path`) escalates first-party writes landing
inside them — this is what catches metadata living at non-`.git`-named resolved
locations (a symlinked `.git`, a `--separate-git-dir` gitdir).

Pure os-level parsing (no git subprocess): this runs on every sandboxed shell
command and every write-tool risk resolution, so it must stay a handful of
stat/open calls and must be structurally incapable of raising into callers.
"""

from __future__ import annotations

import os
from collections.abc import Iterable

# A `.git` pointer file is one line: `gitdir: <path>`. Cap the read so a
# corrupt/hostile file cannot balloon the per-command discovery cost.
_MAX_POINTER_BYTES = 4096


def _read_pointer_target(pointer_path: str, prefix: str) -> str | None:
    """Return the resolved target of a `<prefix> <path>` pointer file, or None."""
    with open(pointer_path, encoding="utf-8", errors="replace") as fh:
        content = fh.read(_MAX_POINTER_BYTES)
    for line in content.splitlines():
        line = line.strip()
        if line.startswith(prefix):
            target = line[len(prefix) :].strip()
            if not target:
                return None
            if not os.path.isabs(target):
                target = os.path.join(os.path.dirname(pointer_path), target)
            return os.path.realpath(target)
    return None


def discover_git_metadata_paths(roots: Iterable[str]) -> tuple[str, ...]:
    """Realpath'd, deduped, existing-only git metadata paths for each root.

    Fail-open with a protected floor: each root is isolated in its own
    try/except and a parse/IO error keeps whatever was already resolved for it —
    the pointer file itself is collected BEFORE parsing, so re-pointing a
    worktree stays denied even when its target cannot be followed. Never raises.
    """
    found: dict[str, None] = {}
    for root in roots:
        try:
            dot_git = os.path.join(root, ".git")
            if os.path.isdir(dot_git):
                found[os.path.realpath(dot_git)] = None
                continue
            if not os.path.isfile(dot_git):
                continue
            # Worktree/submodule pointer: protect the pointer file first —
            # rewriting it would re-point git at attacker-controlled metadata.
            found[os.path.realpath(dot_git)] = None
            gitdir = _read_pointer_target(dot_git, "gitdir:")
            if gitdir is None or not os.path.isdir(gitdir):
                continue
            found[gitdir] = None
            # Linked worktrees keep shared metadata (objects, refs, config) in
            # the common dir named by `<gitdir>/commondir`.
            commondir_file = os.path.join(gitdir, "commondir")
            if os.path.isfile(commondir_file):
                with open(commondir_file, encoding="utf-8", errors="replace") as fh:
                    target = fh.read(_MAX_POINTER_BYTES).strip()
                if target:
                    if not os.path.isabs(target):
                        target = os.path.join(gitdir, target)
                    common = os.path.realpath(target)
                    if os.path.isdir(common):
                        found[common] = None
        except Exception:
            continue
    return tuple(found)


def symlinked_git_paths(roots: Iterable[str]) -> tuple[str, ...]:
    """The `<root>/.git` entries that are symlinks — never raises.

    A symlink inode cannot be protected by bind mounts (they follow the link),
    so backends without a path-pattern deny (bwrap) must fail closed on this
    layout instead of silently leaving the link deletable-and-replaceable.
    """
    out: list[str] = []
    for root in roots:
        try:
            dot_git = os.path.join(root, ".git")
            if os.path.islink(dot_git):
                out.append(dot_git)
        except Exception:
            continue
    return tuple(out)
