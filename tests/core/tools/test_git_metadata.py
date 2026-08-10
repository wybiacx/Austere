"""Tests for git metadata discovery feeding the sandbox read-only overlay."""

from __future__ import annotations

import os

from austere.core.tools.implementations.git import metadata as git_metadata
from austere.core.tools.implementations.git.metadata import discover_git_metadata_paths


def test_discovers_plain_repo_git_dir(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)

    assert discover_git_metadata_paths([str(repo)]) == (os.path.realpath(str(repo / ".git")),)


def test_missing_git_entry_yields_nothing(tmp_path):
    root = tmp_path / "plain"
    root.mkdir()

    assert discover_git_metadata_paths([str(root)]) == ()
    assert discover_git_metadata_paths([str(tmp_path / "nonexistent")]) == ()


def test_worktree_pointer_with_absolute_gitdir(tmp_path):
    gitdir = tmp_path / "main" / ".git" / "worktrees" / "wt"
    gitdir.mkdir(parents=True)
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")

    found = discover_git_metadata_paths([str(wt)])

    # Pointer file first (re-pointing the worktree must stay denied), then gitdir.
    assert found == (os.path.realpath(str(wt / ".git")), os.path.realpath(str(gitdir)))


def test_worktree_pointer_with_relative_gitdir_and_commondir(tmp_path):
    # Layout: main/.git/worktrees/wt with commondir "../.." → main/.git
    common = tmp_path / "main" / ".git"
    gitdir = common / "worktrees" / "wt"
    gitdir.mkdir(parents=True)
    (gitdir / "commondir").write_text("../..\n", encoding="utf-8")
    wt = tmp_path / "wt"
    wt.mkdir()
    rel = os.path.relpath(gitdir, wt)
    (wt / ".git").write_text(f"gitdir: {rel}\n", encoding="utf-8")

    found = discover_git_metadata_paths([str(wt)])

    assert found == (
        os.path.realpath(str(wt / ".git")),
        os.path.realpath(str(gitdir)),
        os.path.realpath(str(common)),
    )


def test_malformed_pointer_keeps_pointer_file_protected(tmp_path):
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / ".git").write_text("this is not a gitdir pointer\n", encoding="utf-8")

    assert discover_git_metadata_paths([str(wt)]) == (os.path.realpath(str(wt / ".git")),)


def test_pointer_to_missing_gitdir_keeps_pointer_file(tmp_path):
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / ".git").write_text(f"gitdir: {tmp_path / 'gone'}\n", encoding="utf-8")

    assert discover_git_metadata_paths([str(wt)]) == (os.path.realpath(str(wt / ".git")),)


def test_dedupes_across_roots(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)

    found = discover_git_metadata_paths([str(repo), str(repo)])

    assert found == (os.path.realpath(str(repo / ".git")),)


def test_discovery_never_raises_and_keeps_protected_floor(tmp_path, monkeypatch):
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / ".git").write_text("gitdir: somewhere\n", encoding="utf-8")
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)

    def boom(pointer_path, prefix):
        raise OSError("cannot read pointer")

    monkeypatch.setattr(git_metadata, "_read_pointer_target", boom)

    found = discover_git_metadata_paths([str(wt), str(repo)])

    # The failing root keeps its pre-parse floor (the pointer file itself) and
    # the failure does not leak into other roots.
    assert os.path.realpath(str(wt / ".git")) in found
    assert os.path.realpath(str(repo / ".git")) in found
