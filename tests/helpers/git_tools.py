"""Shared git repository setup helpers for the first-party git tool tests."""

from __future__ import annotations

import subprocess
from pathlib import Path


def _init_repo(path: Path) -> None:
    """Create a minimal git repo at *path* with one initial commit."""
    subprocess.run(["git", "init"], cwd=path, capture_output=True, check=True)
    subprocess.run(["git", "config", "user.email", "test@test.com"], cwd=path, capture_output=True, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=path, capture_output=True, check=True)
    _make_commit(path, "init")


def _make_commit(path: Path, message: str) -> None:
    subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-m", message],
        cwd=path,
        capture_output=True,
        check=True,
    )
