"""Shared path-containment primitives for workspace-scope risk checks.

Extracted from the filesystem toolset so every tool family that gates
out-of-workspace access (filesystem reads/writes, git repo_path) judges
containment with the SAME canonicalization: symlinks are resolved on BOTH
sides before comparing, which is what defeats `../` and symlink escapes.
Security-relevant logic must not exist as driftable copies.
"""

from __future__ import annotations

import os
from collections.abc import Sequence

_PATH = os.path


def canonical_path(path: str) -> str:
    return _PATH.normcase(_PATH.realpath(_PATH.expanduser(path)))


def is_path_inside(path: str, root: str) -> bool:
    path_real = canonical_path(path)
    root_real = canonical_path(root)
    try:
        return _PATH.commonpath([path_real, root_real]) == root_real
    except ValueError:
        return False


def is_path_inside_any(path: str, roots: Sequence[str]) -> bool:
    return any(is_path_inside(path, root) for root in roots)
