"""工具参数路径的展示规则：第一个工作区根内写相对路径，其余写完整绝对路径。

相对路径只按第一个工作区根解析（与文件系统工具的 `_resolve` 一致），所以其他根
与工作区外一律写绝对路径，不缩写 `~`——读者看到相对路径时，它只可能指一个地方。
`austere://` 资源 URI 原样保留。哪些参数是本地文件路径由工具声明（renderer 的
`display_path_keys`），这里不按参数名猜：`json_parse.path` 之类同名参数不是路径。

只做字面规范化，不碰文件系统：这是展示，不是安全判定。正因为不解析符号链接，
`..` 只允许退回可信的工作区根（它本身是 realpath）；跟在调用方给出的任何路径段
之后的 `..` 原样保留——那一段可能是符号链接，而工具先解析链接再走 `..`，字面折叠
会把目标显示成另一个文件。锚点（`/`、盘符、UNC 的 `//server/share`）原样保留。
分隔符取自平台（`os.sep`/`os.altsep`），所以 Windows 路径在测试里也能按 Windows
语义模拟。没有注入工作区根时回退到 cwd。
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from os import path as os_path
from pathlib import Path
from typing import Any

_DRIVE_RE = re.compile(r"^[A-Za-z]:")

_workspace_root: str | None = None


def set_display_workspace_root(root: str | Path | None) -> None:
    """Pin the root that in-workspace paths display relative to (the first workspace root)."""
    global _workspace_root
    _workspace_root = str(root) if root else None


def display_path(value: str) -> str:
    """Relative inside the first workspace root (`.` for the root), absolute elsewhere."""
    if not isinstance(value, str) or not value or "://" in value:
        return value
    root = _current_root()
    normalized = _anchored_normalize(os_path.expanduser(value), root)
    if root:
        suffix = _relative_display_suffix(normalized, _anchored_normalize(root, ""))
        if suffix is not None:
            return "." if not suffix else _normalize_display_path(suffix)
    return _normalize_display_path(normalized)


def display_path_arguments(arguments: dict[str, Any], keys: Iterable[str]) -> dict[str, Any]:
    """Copy of `arguments` with the declared path-valued `keys` rewritten by `display_path`."""
    display = dict(arguments)
    for key in keys:
        value = display.get(key)
        if isinstance(value, str):
            display[key] = display_path(value)
    return display


def absolute_display_path(value: str) -> str:
    """`value` made absolute against the first workspace root, normalized as displayed."""
    return _anchored_normalize(os_path.expanduser(value), _current_root())


def _current_root() -> str:
    if _workspace_root:
        return _workspace_root
    try:
        return os.getcwd()
    except OSError:
        return ""


def _split_anchor(path: str) -> tuple[str, list[str]]:
    """(anchor, components): separators unified, `.` and empty components dropped.

    The anchor is what `..` never climbs: `/`, a drive (`C:` or `C:/`), or a
    double-separator prefix — a Windows UNC root (server and share included)
    or POSIX's implementation-defined `//`. An empty anchor means a relative
    path; a bare drive (`C:foo`) is drive-relative and is kept as given.
    """
    seps = _display_path_separators()
    sep = seps[0]
    for other in seps[1:]:
        path = path.replace(other, sep)
    anchor = ""
    if _DRIVE_RE.match(path):
        anchor, path = path[:2], path[2:]
        if path.startswith(sep):
            anchor += sep
            path = path.lstrip(sep)
    else:
        leading = len(path) - len(path.lstrip(sep))
        if leading == 2:
            anchor, path = sep * 2, path[2:]
            server_share = path.split(sep, 2)
            if sep != "/" and len(server_share) >= 2 and server_share[0] and server_share[1]:
                anchor += server_share[0] + sep + server_share[1] + sep
                path = server_share[2] if len(server_share) > 2 else ""
        elif leading:
            anchor, path = sep, path.lstrip(sep)
    return anchor, [part for part in path.split(sep) if part not in {"", "."}]


def _anchored_normalize(path: str, root: str) -> str:
    """Normalize `path` (a relative one joined to `root`) without hiding a symlink hop.

    `..` steps back only through the trusted `root` prefix — a resolved real
    path — and only before any component the caller supplied; past that it is
    kept literally, because the component before it may be a symlink.
    """
    sep = _display_path_separators()[0]
    anchor, parts = _split_anchor(path)
    trusted = 0
    if root:
        root_anchor, root_parts = _split_anchor(root)
        if not anchor:
            anchor, parts, trusted = root_anchor, root_parts + parts, len(root_parts)
        elif anchor == root_anchor and parts[: len(root_parts)] == root_parts:
            trusted = len(root_parts)
    kept: list[str] = []
    kept_trusted = 0
    for index, part in enumerate(parts):
        if index < trusted:
            kept.append(part)
            kept_trusted += 1
            continue
        if part == ".." and len(kept) == kept_trusted:
            if kept:
                kept.pop()
                kept_trusted -= 1
                continue
            if anchor.endswith(sep):
                # `..` at a rooted anchor stays there (`/..` is `/`).
                continue
        kept.append(part)
    body = sep.join(kept)
    return anchor + body if anchor or body else "."


def _relative_display_suffix(path: str, root: str) -> str | None:
    seps = _display_path_separators()
    path = _normalize_display_path(path)
    root = _rstrip_display_seps(_normalize_display_path(root), seps)
    if not root:
        return None
    if _rstrip_display_seps(path, seps) == root:
        return ""
    for sep in seps:
        prefix = root if root.endswith(sep) else root + sep
        if path.startswith(prefix):
            return path[len(prefix) :]
    return None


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
