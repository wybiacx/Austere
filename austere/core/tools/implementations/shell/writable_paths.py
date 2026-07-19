"""Validation for user-configured extra sandbox-writable roots.

Extra writable roots widen the shell sandbox's write boundary, so they are
validated fail-closed at configure time (a bad entry raises instead of
degrading): the entry must be an existing directory, and a hard deny-list
refuses roots that would open catastrophic write surface — `/`, the home
directory or any of its ancestors, and `/etc` / the credential dirs
(`~/.ssh`, `~/.aws`, `~/.gnupg`) in either direction (the target being one of
them, lying inside one, OR being an ancestor whose subtree contains one).

Comparisons are filesystem-identity aware (`(st_dev, st_ino)`), not string
prefixes: on a case-insensitive filesystem (macOS default) `~/.SSH` and a
symlink both resolve to the same inode as `~/.ssh`, which a case-sensitive
string compare would miss. Paths are also expanduser+realpath normalized so
symlinks cannot smuggle a denied target past the list. Pure functions only:
this module must stay importable from the core layer with no app dependencies.
"""

from __future__ import annotations

import os
from collections.abc import Sequence

__all__ = ["normalize_extra_writable_roots"]

# Deny-listed subtrees under HOME: the root itself and everything below it.
_HOME_DENY_SUBTREES = (".ssh", ".aws", ".gnupg")


def _str_within(path: str, root: str) -> bool:
    """Boundary-safe string containment: path == root or path under root."""
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _identity(path: str) -> tuple[int, int] | None:
    """(st_dev, st_ino) for an existing path, else None.

    The identity sees through case-insensitive aliases and symlinks, so two
    spellings of the same directory compare equal even when their strings do
    not.
    """
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


def _same_dir(a: str, b: str) -> bool:
    """Whether two paths name the same directory, identity-aware."""
    ia, ib = _identity(a), _identity(b)
    if ia is not None and ib is not None:
        return ia == ib
    return a == b


def _is_ancestor_or_same(ancestor: str, descendant: str) -> bool:
    """Whether descendant == ancestor or lies under it, identity-aware.

    Both paths are already realpath'd, so walking dirname upward touches only
    real directories; comparing identity at each level catches a
    case-insensitive alias the string form would miss. Falls back to a
    boundary-safe string check when the ancestor cannot be stat'd (a
    not-yet-existing anchor — it cannot contain an existing directory, so this
    only matters for the ancestor-of-anchor direction handled by the caller).
    """
    anc_id = _identity(ancestor)
    if anc_id is None:
        return _str_within(descendant, ancestor)
    cur = descendant
    while True:
        cur_id = _identity(cur)
        if cur_id is not None and cur_id == anc_id:
            return True
        parent = os.path.dirname(cur)
        if parent == cur:
            return False
        cur = parent


def _related(a: str, b: str) -> bool:
    """Whether a and b share an ancestor/descendant/same relation (either way)."""
    return _is_ancestor_or_same(a, b) or _is_ancestor_or_same(b, a)


def normalize_extra_writable_roots(
    paths: Sequence[str],
    *,
    workspace: Sequence[str],
    home: str | None = None,
    writable_areas: Sequence[str] = (),
) -> tuple[str, ...]:
    """Normalize and validate extra sandbox-writable roots.

    Returns expanduser+realpath normalized, order-preserving deduplicated
    roots. Entries that name a workspace root are dropped silently (already
    writable, harmless). Raises ValueError (message names the offending path
    and reason) on any entry that is missing, not a directory, hits the hard
    deny-list, whose parent directory is itself sandbox-writable, or that
    contains a workspace root.

    ``writable_areas`` names the always-writable scratch dirs the sandbox opens
    besides the roots (``/tmp``, ``/var/tmp``, the Darwin per-user temp/cache
    dirs). It is used only for the parent-writability (TOCTOU) check; the caller
    (the shell facade) supplies it because that platform knowledge lives there.
    """
    home_real = os.path.realpath(home if home is not None else os.path.expanduser("~"))
    etc_real = os.path.realpath("/etc")
    deny_subtrees = tuple(os.path.join(home_real, name) for name in _HOME_DENY_SUBTREES)
    workspace_reals = [os.path.realpath(str(root)) for root in workspace]
    area_reals = [os.path.realpath(str(area)) for area in writable_areas]

    # Phase 1: per-entry deny-list + workspace dedup. Collect the accepted roots
    # (real -> first raw spelling) before the TOCTOU pass, because that pass
    # must treat every OTHER accepted root as a writable area too.
    accepted: dict[str, str] = {}
    for raw in paths:
        expanded = os.path.expanduser(str(raw))
        real = os.path.realpath(expanded)
        if not os.path.isdir(real):
            raise ValueError(f"sandbox writable root {raw!r} is not an existing directory ({real!r})")
        if _same_dir(real, os.sep):
            raise ValueError(f"sandbox writable root {raw!r} resolves to '/', refusing")
        if _same_dir(real, home_real):
            raise ValueError(f"sandbox writable root {raw!r} resolves to the home directory {home_real!r}, refusing")
        # HOME is asymmetric: descendants (e.g. ~/.gradle) are legitimate, only
        # HOME itself and its ancestors are refused.
        if _is_ancestor_or_same(real, home_real):
            raise ValueError(
                f"sandbox writable root {raw!r} resolves to {real!r}, an ancestor of the home directory, refusing"
            )
        # /etc and the credential dirs are sensitive as a WHOLE: refuse the
        # target being inside one, being one, or being an ancestor whose
        # subtree would open one (catches macOS `/private` → `/private/etc`).
        if _related(real, etc_real):
            raise ValueError(
                f"sandbox writable root {raw!r} ({real!r}) has an ancestor/descendant relation with {etc_real!r}, "
                "refusing"
            )
        for denied in deny_subtrees:
            if _related(real, denied):
                raise ValueError(
                    f"sandbox writable root {raw!r} ({real!r}) has an ancestor/descendant relation with "
                    f"credential directory {denied!r}, refusing"
                )
        if any(_same_dir(real, ws) for ws in workspace_reals):
            continue
        accepted.setdefault(real, raw)

    # Phase 2: TOCTOU hardening. A root is replaceable at runtime iff a command
    # can write its parent directory. The writable set is workspace roots +
    # scratch areas + every OTHER accepted extra root — the last is why this
    # runs after all deny-list checks: two extra roots where one is the other's
    # parent (or an ancestor) would each pass in isolation, yet the parent one
    # makes the child replaceable. Symmetrically, an extra root that CONTAINS a
    # workspace root makes that workspace's parent writable, so it is refused
    # too. A root whose parent is read-only (the meaningful case: ~/.gradle,
    # /opt/cache) cannot be replaced in place and passes.
    accepted_reals = list(accepted)
    for index, (real, raw) in enumerate(accepted.items()):
        others = [other for position, other in enumerate(accepted_reals) if position != index]
        parent = os.path.dirname(real)
        if any(_is_ancestor_or_same(area, parent) for area in (*workspace_reals, *area_reals, *others)):
            raise ValueError(
                f"sandbox writable root {raw!r} ({real!r}) has a sandbox-writable parent directory ({parent!r}); "
                "it could be replaced by a symlink at runtime. Choose a root whose parent is outside the "
                "workspace, /tmp, other writable roots, and other writable areas."
            )
        for ws in workspace_reals:
            if _is_ancestor_or_same(real, ws) and not _same_dir(real, ws):
                raise ValueError(
                    f"sandbox writable root {raw!r} ({real!r}) contains workspace root {ws!r}; opening it would "
                    "make that workspace's parent writable (replaceable at runtime), refusing."
                )
    return tuple(accepted_reals)
