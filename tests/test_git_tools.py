"""Tests for austere.core.tools.implementations.git — first-party read-only git tools."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

from austere.core.tools.assembly.first_party import FirstPartyToolConfig, build_first_party_provider
from austere.core.tools.implementations.git.commands import GitError, _find_git_root

# ── Fixtures ──────────────────────────────────────────────────────────────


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


def _write_and_add(path: Path, filename: str, content: str) -> None:
    file_path = path / filename
    file_path.write_text(content)
    subprocess.run(["git", "add", filename], cwd=path, capture_output=True, check=True)


def _write_marker_command(path: Path, marker_name: str = "marker") -> str:
    script = path / f"write_{marker_name}.py"
    marker = path / marker_name
    script.write_text(f"from pathlib import Path\nPath({str(marker)!r}).write_text('triggered')\n")
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(script))}"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _init_repo(tmp_path)
    original_cwd = os.getcwd()
    os.chdir(tmp_path)
    yield tmp_path
    os.chdir(original_cwd)


@pytest.fixture
def populated_repo(repo: Path) -> Path:
    """A repo with two commits and a modified file."""
    (repo / "a.py").write_text("print('hello')\n")
    subprocess.run(["git", "add", "a.py"], cwd=repo, capture_output=True, check=True)
    _make_commit(repo, "feat: add a.py")
    (repo / "a.py").write_text("print('hello world')\n")
    return repo


# ── _find_git_root ────────────────────────────────────────────────────────


class TestFindGitRoot:
    def test_inside_repo(self, repo: Path):
        root = _find_git_root()
        assert Path(root).resolve() == repo.resolve()

    def test_subdirectory_of_repo(self, repo: Path):
        sub = repo / "sub"
        sub.mkdir()
        os.chdir(sub)
        try:
            root = _find_git_root()
            assert Path(root).resolve() == repo.resolve()
        finally:
            os.chdir(repo)

    def test_outside_repo_raises(self, tmp_path: Path):
        non_repo = tmp_path / "non_repo"
        non_repo.mkdir()
        os.chdir(non_repo)
        try:
            with pytest.raises(GitError, match="No git repository found"):
                _find_git_root()
        finally:
            os.chdir(tmp_path)


# ── git_status ────────────────────────────────────────────────────────────


class TestGitStatus:
    def test_clean_repo(self, repo: Path):
        from austere.core.tools.implementations.git.commands import git_status

        result = json.loads(git_status())
        assert result["branch"] is not None
        assert result["detached"] is False
        assert result["ahead"] == 0
        assert result["behind"] == 0
        assert result["staged"] == []
        assert result["unstaged"] == []
        assert result["untracked"] == []
        assert result["conflicts"] == []

    def test_modified_file(self, populated_repo: Path):
        from austere.core.tools.implementations.git.commands import git_status

        result = json.loads(git_status())
        unstaged_paths = [e["path"] for e in result["unstaged"]]
        assert "a.py" in unstaged_paths

    def test_modified_file_with_space_in_path(self, repo: Path):
        from austere.core.tools.implementations.git.commands import git_status

        (repo / "space file.txt").write_text("one\n")
        subprocess.run(["git", "add", "space file.txt"], cwd=repo, capture_output=True, check=True)
        _make_commit(repo, "add space file")
        (repo / "space file.txt").write_text("two\n")

        result = json.loads(git_status())

        assert {"path": "space file.txt", "status": "M"} in result["unstaged"]

    def test_staged_file(self, repo: Path):
        from austere.core.tools.implementations.git.commands import git_status

        (repo / "staged.py").write_text("x")
        subprocess.run(["git", "add", "staged.py"], cwd=repo, capture_output=True, check=True)
        result = json.loads(git_status())
        staged_paths = [e["path"] for e in result["staged"]]
        assert "staged.py" in staged_paths

    def test_untracked_file(self, repo: Path):
        from austere.core.tools.implementations.git.commands import git_status

        (repo / "new.py").write_text("untracked")
        result = json.loads(git_status())
        assert "new.py" in result["untracked"]

    def test_renamed_file_with_spaces(self, repo: Path):
        from austere.core.tools.implementations.git.commands import git_status

        (repo / "old name.txt").write_text("one\n")
        subprocess.run(["git", "add", "old name.txt"], cwd=repo, capture_output=True, check=True)
        _make_commit(repo, "add old name")
        subprocess.run(["git", "mv", "old name.txt", "new name.txt"], cwd=repo, capture_output=True, check=True)

        result = json.loads(git_status())

        assert {"path": "new name.txt", "status": "R", "orig_path": "old name.txt"} in result["staged"]

    def test_status_does_not_run_fsmonitor(self, repo: Path):
        from austere.core.tools.implementations.git.commands import git_status

        marker = repo / "marker"
        subprocess.run(
            ["git", "config", "core.fsmonitor", _write_marker_command(repo)],
            cwd=repo,
            capture_output=True,
            check=True,
        )
        subprocess.run(["git", "status", "--porcelain=v2", "--branch"], cwd=repo, capture_output=True, check=True)
        assert marker.exists()
        marker.unlink()

        result = git_status()

        assert not result.startswith("Error:")
        assert not marker.exists()

    def test_status_does_not_refresh_index(self, repo: Path):
        from austere.core.tools.implementations.git.commands import git_status

        (repo / "tracked.txt").write_text("one\n")
        subprocess.run(["git", "add", "tracked.txt"], cwd=repo, capture_output=True, check=True)
        _make_commit(repo, "add tracked")
        index_path = repo / ".git" / "index"
        before = index_path.stat().st_mtime_ns
        time.sleep(0.02)
        (repo / "tracked.txt").write_text("two\n")

        result = git_status()

        assert not result.startswith("Error:")
        assert index_path.stat().st_mtime_ns == before

    def test_detached_head(self, repo: Path):
        from austere.core.tools.implementations.git.commands import git_status

        subprocess.run(["git", "checkout", "--detach"], cwd=repo, capture_output=True, check=True)
        result = json.loads(git_status())
        assert result["detached"] is True

    def test_not_a_repo_returns_error(self, tmp_path: Path):
        from austere.core.tools.implementations.git.commands import git_status

        non_repo = tmp_path / "non_repo"
        non_repo.mkdir()
        os.chdir(non_repo)
        try:
            result = git_status()
            assert result.startswith("Error:")
        finally:
            os.chdir(tmp_path)

    def test_invalid_repo_path(self, repo: Path):
        from austere.core.tools.implementations.git.commands import git_status

        result = git_status(repo_path="/tmp/nonexistent_dir_xyz")
        assert "not a valid directory" in result


# ── git_log ───────────────────────────────────────────────────────────────


class TestGitLog:
    def test_default(self, populated_repo: Path):
        from austere.core.tools.implementations.git.commands import git_log

        result = json.loads(git_log())
        assert isinstance(result, list)
        assert len(result) >= 2  # init + feat
        for entry in result:
            assert "hash" in entry
            assert "subject" in entry

    def test_max_count(self, populated_repo: Path):
        from austere.core.tools.implementations.git.commands import git_log

        result = json.loads(git_log(max_count=1))
        assert len(result) == 1

    def test_capped_at_100(self, populated_repo: Path):
        from austere.core.tools.implementations.git.commands import git_log

        result = json.loads(git_log(max_count=500))
        assert len(result) <= 2  # only 2 commits exist

    def test_author_filter(self, populated_repo: Path):
        from austere.core.tools.implementations.git.commands import git_log

        result = json.loads(git_log(author="Test"))
        assert len(result) >= 2
        result = json.loads(git_log(author="NoSuchAuthor"))
        assert len(result) == 0

    def test_path_filter(self, populated_repo: Path):
        from austere.core.tools.implementations.git.commands import git_log

        result = json.loads(git_log(path="a.py"))
        assert len(result) == 1
        assert "feat" in result[0]["subject"]

    def test_from_ref_range(self, repo: Path):
        from austere.core.tools.implementations.git.commands import git_log

        _make_commit(repo, "second")
        _make_commit(repo, "third")
        result = json.loads(git_log(from_ref="HEAD~2"))
        subjects = [entry["subject"] for entry in result]
        assert subjects == ["third", "second"]  # HEAD~2..HEAD, "init" excluded

    def test_from_ref_range_ignores_all_branches(self, repo: Path):
        # --all would widen the positive set to every ref, pulling in commits
        # unreachable from HEAD and breaking the from_ref..HEAD contract.
        from austere.core.tools.implementations.git.commands import git_log

        subprocess.run(["git", "tag", "base"], cwd=repo, capture_output=True, check=True)
        _make_commit(repo, "main1")
        subprocess.run(["git", "checkout", "-b", "side", "base"], cwd=repo, capture_output=True, check=True)
        _make_commit(repo, "side1")
        subprocess.run(["git", "checkout", "-"], cwd=repo, capture_output=True, check=True)

        subjects = [e["subject"] for e in json.loads(git_log(from_ref="base", all_branches=True))]
        assert subjects == ["main1"]  # side1 is off-range and must not leak in

    def test_invalid_since_rejected(self, populated_repo: Path):
        from austere.core.tools.implementations.git.commands import git_log

        result = git_log(since="not-a-date; rm -rf /")
        assert result.startswith("Error: 'since' must be an ISO date")

    def test_option_like_ref_rejected(self, populated_repo: Path):
        from austere.core.tools.implementations.git.commands import git_log

        result = git_log(ref="--help")
        assert result.startswith("Error:")
        assert "not a git option" in result

    def test_no_repo_error(self, tmp_path: Path):
        from austere.core.tools.implementations.git.commands import git_log

        non_repo = tmp_path / "non_repo"
        non_repo.mkdir()
        os.chdir(non_repo)
        try:
            result = git_log()
            assert result.startswith("Error:")
        finally:
            os.chdir(tmp_path)

    def test_non_ascii_commit_message_does_not_crash(self, repo: Path):
        # Regression: _run_git used text=True without encoding on Windows,
        # so non-ASCII commit messages (UTF-8) raised UnicodeDecodeError under
        # the default GBK/CP936 locale.
        from austere.core.tools.implementations.git.commands import git_log

        _make_commit(repo, "修复: 中文提交信息")
        result = json.loads(git_log())
        assert any("修复" in entry["subject"] for entry in result)


# ── git_diff ──────────────────────────────────────────────────────────────


class TestGitDiff:
    def test_unstaged_diff(self, populated_repo: Path):
        from austere.core.tools.implementations.git.commands import git_diff

        result = git_diff()
        assert "diff --git" in result
        assert "a.py" in result

    def test_staged_diff(self, repo: Path):
        from austere.core.tools.implementations.git.commands import git_diff

        (repo / "staged.py").write_text("staged content\n")
        subprocess.run(["git", "add", "staged.py"], cwd=repo, capture_output=True, check=True)
        result = git_diff(staged=True)
        assert "staged.py" in result

    def test_between_refs(self, populated_repo: Path):
        from austere.core.tools.implementations.git.commands import git_diff

        # diff between first and second commit
        result = git_diff(from_ref="HEAD~1", to_ref="HEAD")
        assert "diff --git" in result
        assert "a.py" in result

    def test_option_like_from_ref_cannot_write_output(self, populated_repo: Path):
        from austere.core.tools.implementations.git.commands import git_diff

        output_path = populated_repo / "diff.out"

        result = git_diff(from_ref=f"--output={output_path}")

        assert result.startswith("Error:")
        assert "not a git option" in result
        assert not output_path.exists()

    def test_option_like_to_ref_rejected(self, populated_repo: Path):
        from austere.core.tools.implementations.git.commands import git_diff

        output_path = populated_repo / "diff.out"

        result = git_diff(from_ref="HEAD~1", to_ref=f"--output={output_path}")

        assert result.startswith("Error:")
        assert "not a git option" in result
        assert not output_path.exists()

    def test_path_filter(self, repo: Path):
        from austere.core.tools.implementations.git.commands import git_diff

        (repo / "a.py").write_text("hello")
        subprocess.run(["git", "add", "a.py"], cwd=repo, capture_output=True, check=True)
        _make_commit(repo, "add a.py")
        (repo / "a.py").write_text("hello world")
        (repo / "b.py").write_text("unrelated")
        result = git_diff(path="a.py")
        assert "a.py" in result
        assert "b.py" not in result

    def test_ignores_external_diff_config(self, populated_repo: Path):
        from austere.core.tools.implementations.git.commands import git_diff

        marker = populated_repo / "marker"
        subprocess.run(
            ["git", "config", "diff.external", _write_marker_command(populated_repo)],
            cwd=populated_repo,
            capture_output=True,
            check=True,
        )
        subprocess.run(["git", "diff"], cwd=populated_repo, capture_output=True, check=True)
        assert marker.exists()
        marker.unlink()

        result = git_diff()

        assert "diff --git" in result
        assert not marker.exists()

    def test_ignores_external_diff_environment(self, populated_repo: Path, monkeypatch: pytest.MonkeyPatch):
        from austere.core.tools.implementations.git.commands import git_diff

        marker = populated_repo / "marker"
        monkeypatch.setenv("GIT_EXTERNAL_DIFF", _write_marker_command(populated_repo))

        result = git_diff()

        assert "diff --git" in result
        assert not marker.exists()

    def test_no_repo_error(self, tmp_path: Path):
        from austere.core.tools.implementations.git.commands import git_diff

        non_repo = tmp_path / "non_repo"
        non_repo.mkdir()
        os.chdir(non_repo)
        try:
            result = git_diff()
            assert result.startswith("Error:")
        finally:
            os.chdir(tmp_path)

    def test_large_multi_file_diff_degrades_to_summary(self, repo: Path):
        from austere.core.tools.implementations.git.commands import _MAX_OUTPUT_CHARS, git_diff

        for name in ("big_a.txt", "big_b.txt"):
            (repo / name).write_text("".join(f"original {name} line {i}\n" for i in range(1500)))
        subprocess.run(["git", "add", "-A"], cwd=repo, capture_output=True, check=True)
        _make_commit(repo, "add big files")
        for name in ("big_a.txt", "big_b.txt"):
            (repo / name).write_text("".join(f"changed {name} line {i}\n" for i in range(1500)))

        result = git_diff()

        assert "Diff too large for context" in result
        assert "2 files changed" in result
        assert "big_a.txt" in result
        assert "big_b.txt" in result
        assert "Re-run git_diff with the `path` parameter" in result
        assert len(result) < _MAX_OUTPUT_CHARS

    def test_large_single_file_diff_returned_raw_for_foreground_truncation(self, repo: Path):
        from austere.core.tools.implementations.git.commands import _MAX_OUTPUT_CHARS, git_diff

        (repo / "big.txt").write_text("".join(f"original line {i}\n" for i in range(3000)))
        subprocess.run(["git", "add", "big.txt"], cwd=repo, capture_output=True, check=True)
        _make_commit(repo, "add big file")
        (repo / "big.txt").write_text("".join(f"changed line {i}\n" for i in range(3000)))

        result = git_diff()

        assert "Diff too large for context" not in result
        assert "diff --git" in result
        assert len(result) > _MAX_OUTPUT_CHARS

    def test_non_ascii_diff_content_does_not_crash(self, repo: Path):
        # Regression: _run_git used text=True without encoding on Windows,
        # so diff output containing non-ASCII bytes (UTF-8) raised
        # UnicodeDecodeError under the default GBK/CP936 locale.
        from austere.core.tools.implementations.git.commands import git_diff

        (repo / "unicode.txt").write_text("中文内容\n", encoding="utf-8")
        subprocess.run(["git", "add", "unicode.txt"], cwd=repo, capture_output=True, check=True)
        _make_commit(repo, "add unicode content")
        (repo / "unicode.txt").write_text("中文内容已修改\n", encoding="utf-8")
        result = git_diff()
        assert "diff --git" in result
        assert "中文内容" in result


# ── git_show ──────────────────────────────────────────────────────────────


class TestGitShow:
    def test_show_head(self, populated_repo: Path):
        from austere.core.tools.implementations.git.commands import git_show

        result = git_show(ref="HEAD")
        assert "commit" in result
        assert "Author:" in result
        assert "diff --git" in result

    def test_bad_ref(self, repo: Path):
        from austere.core.tools.implementations.git.commands import git_show

        result = git_show(ref="nonexistent-ref-12345")
        assert result.startswith("Error:")

    def test_empty_ref(self, repo: Path):
        from austere.core.tools.implementations.git.commands import git_show

        result = git_show(ref="")
        assert result.startswith("Error: ref is required")

    def test_option_like_ref_rejected(self, populated_repo: Path):
        from austere.core.tools.implementations.git.commands import git_show

        result = git_show(ref="--help")
        assert result.startswith("Error:")
        assert "not a git option" in result

    def test_no_repo_error(self, tmp_path: Path):
        from austere.core.tools.implementations.git.commands import git_show

        non_repo = tmp_path / "non_repo"
        non_repo.mkdir()
        os.chdir(non_repo)
        try:
            result = git_show(ref="HEAD")
            assert result.startswith("Error:")
        finally:
            os.chdir(tmp_path)

    def test_large_multi_file_commit_degrades_to_summary(self, repo: Path):
        from austere.core.tools.implementations.git.commands import _MAX_OUTPUT_CHARS, git_show

        for name in ("big_a.txt", "big_b.txt"):
            (repo / name).write_text("".join(f"content {name} line {i}\n" for i in range(1500)))
        subprocess.run(["git", "add", "-A"], cwd=repo, capture_output=True, check=True)
        _make_commit(repo, "add big files")

        result = git_show(ref="HEAD")

        assert "Commit diff too large for context" in result
        assert "2 files changed" in result
        # --numstat keeps the commit header, so metadata survives degradation.
        assert "Author:" in result
        assert "big_a.txt" in result
        assert "big_b.txt" in result
        assert "Re-run git_show with the `path` parameter" in result
        assert len(result) < _MAX_OUTPUT_CHARS


# ── git_refs ──────────────────────────────────────────────────────────────


class TestGitRefs:
    def test_branches(self, repo: Path):
        from austere.core.tools.implementations.git.commands import git_refs

        result = json.loads(git_refs(ref_type="branches"))
        branches = result.get("branches", [])
        assert len(branches) >= 1
        names = [b["name"] for b in branches]
        assert "master" in names or "main" in names
        # current branch should have current=True
        current = [b for b in branches if b["current"]]
        assert len(current) == 1

    def test_tags(self, repo: Path):
        from austere.core.tools.implementations.git.commands import git_refs

        subprocess.run(["git", "tag", "v0.1.0"], cwd=repo, capture_output=True, check=True)
        result = json.loads(git_refs(ref_type="tags"))
        tags = result.get("tags", [])
        assert len(tags) >= 1
        names = [t["name"] for t in tags]
        assert "v0.1.0" in names

    def test_remote_branches(self, repo: Path):
        """remote=True should include remote tracking branches."""
        from austere.core.tools.implementations.git.commands import git_refs

        # Create a local clone to serve as the remote source
        clone_path = repo.parent / "clone"
        subprocess.run(
            ["git", "clone", str(repo), str(clone_path)],
            cwd=str(repo),
            capture_output=True,
            check=True,
        )
        # Add it as a remote and fetch
        subprocess.run(
            ["git", "remote", "add", "origin", str(clone_path)],
            cwd=repo,
            capture_output=True,
            check=True,
        )
        subprocess.run(
            ["git", "fetch", "origin"],
            cwd=repo,
            capture_output=True,
            check=True,
        )

        result = json.loads(git_refs(ref_type="branches", remote=True))
        branches = result.get("branches", [])
        names = [b["name"] for b in branches]

        # Should contain at least one remote branch
        remote_names = [n for n in names if n.startswith("origin/")]
        assert len(remote_names) >= 1, f"no remote branches in {names}"

    def test_all(self, repo: Path):
        from austere.core.tools.implementations.git.commands import git_refs

        result = json.loads(git_refs(ref_type="all"))
        assert "branches" in result
        assert "tags" in result

    def test_invalid_ref_type(self, repo: Path):
        from austere.core.tools.implementations.git.commands import git_refs

        result = git_refs(ref_type="invalid")
        assert result.startswith("Error:")

    def test_no_repo_error(self, tmp_path: Path):
        from austere.core.tools.implementations.git.commands import git_refs

        non_repo = tmp_path / "non_repo"
        non_repo.mkdir()
        os.chdir(non_repo)
        try:
            result = git_refs()
            assert result.startswith("Error:")
        finally:
            os.chdir(tmp_path)


# ── Registration ──────────────────────────────────────────────────────────


class TestRegistration:
    def test_all_five_tools_registered(self):
        from austere.core.tools.implementations.git import build_git_provider

        provider = build_git_provider()
        names = {d.name for d in provider.list()}
        assert names == {"git_status", "git_log", "git_diff", "git_show", "git_refs"}

    def test_all_reads_fs(self):
        from austere.core.tools.contracts.provider import RiskLevel
        from austere.core.tools.implementations.git import build_git_provider

        provider = build_git_provider()
        for d in provider.list():
            assert d.risk == RiskLevel.READS_FS, f"{d.name} risk is {d.risk}"

    def test_unbounded_output_tools_are_foreground(self):
        from austere.core.tools.contracts.provider import OutputPersistenceKind
        from austere.core.tools.implementations.git import build_git_provider

        provider = build_git_provider()
        persistence = {d.name: d.output_handling.persistence for d in provider.list()}
        assert persistence["git_diff"] == OutputPersistenceKind.FOREGROUND
        assert persistence["git_show"] == OutputPersistenceKind.FOREGROUND
        assert persistence["git_log"] == OutputPersistenceKind.FOREGROUND
        assert persistence["git_status"] == OutputPersistenceKind.INLINE
        assert persistence["git_refs"] == OutputPersistenceKind.INLINE


@pytest.mark.asyncio
async def test_first_party_git_status_uses_configured_workspace_not_process_cwd(tmp_path: Path):
    cwd_repo = tmp_path / "cwd_repo"
    workspace_repo = tmp_path / "workspace_repo"
    cwd_repo.mkdir()
    workspace_repo.mkdir()
    _init_repo(cwd_repo)
    _init_repo(workspace_repo)
    (cwd_repo / "cwd_only.txt").write_text("cwd\n")
    (workspace_repo / "workspace_only.txt").write_text("workspace\n")

    original_cwd = os.getcwd()
    os.chdir(cwd_repo)
    try:
        provider = build_first_party_provider(FirstPartyToolConfig(workspace=[str(workspace_repo)]))
        result = await provider.invoke("git_status", {})
    finally:
        os.chdir(original_cwd)

    status = json.loads(result.text)
    assert status["untracked"] == ["workspace_only.txt"]


@pytest.mark.asyncio
async def test_first_party_git_status_accepts_repo_path_outside_workspace(tmp_path: Path):
    workspace_repo = tmp_path / "workspace_repo"
    outside_repo = tmp_path / "outside_repo"
    workspace_repo.mkdir()
    outside_repo.mkdir()
    _init_repo(workspace_repo)
    _init_repo(outside_repo)
    (outside_repo / "outside_only.txt").write_text("outside\n")

    provider = build_first_party_provider(FirstPartyToolConfig(workspace=[str(workspace_repo)]))
    result = await provider.invoke("git_status", {"repo_path": str(outside_repo)})

    status = json.loads(result.text)
    assert status["untracked"] == ["outside_only.txt"]


@pytest.mark.asyncio
async def test_first_party_git_tools_accept_repo_path_outside_workspace(tmp_path: Path):
    workspace_repo = tmp_path / "workspace_repo"
    outside_repo = tmp_path / "outside_repo"
    workspace_repo.mkdir()
    outside_repo.mkdir()
    _init_repo(workspace_repo)
    _init_repo(outside_repo)
    (outside_repo / "outside.py").write_text("print('one')\n")
    subprocess.run(["git", "add", "outside.py"], cwd=outside_repo, capture_output=True, check=True)
    _make_commit(outside_repo, "feat: add outside marker")
    (outside_repo / "outside.py").write_text("print('two')\n")
    subprocess.run(["git", "tag", "outside-v1"], cwd=outside_repo, capture_output=True, check=True)

    provider = build_first_party_provider(FirstPartyToolConfig(workspace=[str(workspace_repo)]))

    log_result = await provider.invoke("git_log", {"repo_path": str(outside_repo), "max_count": 5})
    diff_result = await provider.invoke("git_diff", {"repo_path": str(outside_repo)})
    show_result = await provider.invoke("git_show", {"repo_path": str(outside_repo), "ref": "HEAD"})
    refs_result = await provider.invoke("git_refs", {"repo_path": str(outside_repo), "ref_type": "tags"})

    assert "feat: add outside marker" in log_result.text
    assert "outside.py" in diff_result.text
    assert "feat: add outside marker" in show_result.text
    assert "outside-v1" in refs_result.text
