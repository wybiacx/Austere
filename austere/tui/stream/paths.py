"""展示路径的缩短与平台分隔符。

只读批次的一行摘要与 live 浮层都要在有限宽度里放下路径，长的绝对前缀正是放不下
的原因。纯函数、无状态、不依赖本包其余模块。
"""

from __future__ import annotations

import os
from os import path as os_path


def _tree_root(path: str) -> str:
    """The `root/` cell of a read-batch tree item; `.` for the workspace root."""
    if path in {"", "."}:
        return "."
    display = _shorten_display_path(path)
    if display in {"", "."}:
        return "."
    return display if display.endswith("/") else f"{display}/"


def _shorten_display_path(path: str) -> str:
    """Relativize absolute roots against cwd (workspace), then the home dir.

    Long absolute prefixes are what keep the one-line batch summary from
    fitting; paths outside both stay untouched.
    """
    if not path:
        return path
    try:
        cwd = os.getcwd()
    except OSError:
        cwd = ""
    if cwd:
        suffix = _relative_display_suffix(path, cwd)
        if suffix is not None:
            return "." if not suffix else _normalize_display_path(suffix)
    home = os_path.expanduser("~")
    if home and home != "~":
        suffix = _relative_display_suffix(path, home)
        if suffix is not None:
            return "~" if not suffix else f"~/{_normalize_display_path(suffix)}"
    return _normalize_display_path(path)


def _relative_display_suffix(path: str, root: str) -> str | None:
    seps = _display_path_separators()
    path = _normalize_display_path(path)
    root = _rstrip_display_seps(_normalize_display_path(root), seps)
    if not root:
        return None
    if _rstrip_display_seps(path, seps) == root:
        return ""
    for sep in seps:
        prefix = root + sep
        if path.startswith(prefix):
            return path[len(prefix) :]
    return None


def _split_display_path(path: str) -> tuple[str, str]:
    """Split *path* into (parent, leaf) using the platform display separators.

    Shares the separator source with ``_shorten_display_path`` so Windows
    separators are handled consistently instead of relying on ``os.path``.
    """
    idx = max((path.rfind(sep) for sep in _display_path_separators()), default=-1)
    if idx < 0:
        return "", path
    # Keep the separator as parent for a root-anchored path (e.g. "/foo"),
    # matching os.path.split so the root is not collapsed to ".".
    return path[:idx] or path[idx], path[idx + 1 :]


def _display_path_separators() -> tuple[str, ...]:
    seps: list[str] = []
    for sep in (os.sep, os.altsep):
        if sep and sep not in seps:
            seps.append(sep)
    return tuple(seps) or ("/",)


def _rstrip_display_seps(path: str, seps: tuple[str, ...]) -> str:
    stripped = path.rstrip("".join(seps))
    return path if path and not stripped else stripped


def _normalize_display_path(path: str) -> str:
    return path.replace("\\", "/") if "\\" in _display_path_separators() else path
