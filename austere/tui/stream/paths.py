"""只读批次的路径切分与树根单元格。

路径的展示规则（工作区内相对、其余绝对）住在 `layout/paths.py`，renderer 与
本包共用；这里只留批次语法自己的切分。`os` / `os_path` 保留在模块命名空间里，
供测试按本模块路径打桩。
"""

from __future__ import annotations

import os  # noqa: F401 — 测试经 `austere.tui.stream.paths.os` 打桩平台分隔符与 cwd
from os import path as os_path  # noqa: F401 — 同上，打桩 expanduser

from austere.tui.layout.paths import (
    _display_path_separators,
    _normalize_display_path,
    _relative_display_suffix,
    _rstrip_display_seps,
    display_path,
)

__all__ = [
    "_display_path_separators",
    "_normalize_display_path",
    "_relative_display_suffix",
    "_rstrip_display_seps",
    "_shorten_display_path",
    "_split_display_path",
    "_tree_root",
]


def _tree_root(path: str) -> str:
    """The `root/` cell of a read-batch tree item; `.` for the workspace root."""
    if path in {"", "."}:
        return "."
    display = _shorten_display_path(path)
    if display in {"", "."}:
        return "."
    return display if display.endswith("/") else f"{display}/"


def _shorten_display_path(path: str) -> str:
    """The batch's view of `layout.paths.display_path` (empty stays empty)."""
    if not path:
        return path
    return display_path(path)


def _split_display_path(path: str) -> tuple[str, str]:
    """Split *path* into (parent, leaf) using the platform display separators.

    Shares the separator source with ``display_path`` so Windows separators
    are handled consistently instead of relying on ``os.path``.
    """
    idx = max((path.rfind(sep) for sep in _display_path_separators()), default=-1)
    if idx < 0:
        return "", path
    # Keep the separator as parent for a root-anchored path (e.g. "/foo"),
    # matching os.path.split so the root is not collapsed to ".".
    return path[:idx] or path[idx], path[idx + 1 :]
