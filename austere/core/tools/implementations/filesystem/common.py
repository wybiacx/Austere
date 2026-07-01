from __future__ import annotations

import fnmatch
import json
import os
import shutil

# Detected once at import, matching the convention in shell/posix.py
# (``_UNSHARE_AVAILABLE``). Tests monkeypatch this module global to switch the
# text-search tool surface between the ripgrep-backed ``rg`` tool and the
# pure-Python ``grep`` fallback.
_RG_PATH: str | None = shutil.which("rg")


def ripgrep_available() -> bool:
    """Whether ripgrep is on PATH, deciding which text-search tool is exposed."""
    return _RG_PATH is not None


def _json_result(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)


def _normalize_workspace_paths(paths: list[str], *, path_module=os.path) -> list[str]:
    return [path_module.realpath(path_module.abspath(path_module.expanduser(p))) for p in paths]


def _relative_posix(path: str, root: str) -> str:
    rel = os.path.relpath(path, root)
    if rel == ".":
        return "."
    return rel.replace(os.sep, "/")


def _split_globs(patterns: str) -> list[str]:
    return [pattern.strip() for pattern in patterns.split(",") if pattern.strip()]


def _matches_any_glob(rel_path: str, basename: str, patterns: list[str]) -> bool:
    if not patterns:
        return False
    return any(fnmatch.fnmatch(rel_path, pattern) or fnmatch.fnmatch(basename, pattern) for pattern in patterns)


def _matches_exclude_glob(rel_path: str, basename: str, patterns: list[str]) -> bool:
    if _matches_any_glob(rel_path, basename, patterns):
        return True
    for pattern in patterns:
        if not pattern.endswith("/**"):
            continue
        prefix = pattern[:-3].rstrip("/")
        if rel_path == prefix or rel_path.startswith(f"{prefix}/"):
            return True
    return False


def _should_skip_dir(dirname: str, rel_path: str, exclude_patterns: list[str]) -> bool:
    return _matches_exclude_glob(rel_path, dirname, exclude_patterns)
