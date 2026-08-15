"""Tests for austere.core.tools.implementations.git.commands — read-only git commands."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

from austere.core.tools.implementations.git.commands import GitError, _find_git_root
from tests.helpers.git_tools import _init_repo, _make_commit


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
        original_cwd = os.getcwd()
        os.chdir(non_repo)
        try:
            with pytest.raises(GitError, match="No git repository found"):
                _find_git_root()
        finally:
            os.chdir(original_cwd)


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
        original_cwd = os.getcwd()
        os.chdir(non_repo)
        try:
            result = git_status()
            assert result.startswith("Error:")
        finally:
            os.chdir(original_cwd)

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
        original_cwd = os.getcwd()
        os.chdir(non_repo)
        try:
            result = git_log()
            assert result.startswith("Error:")
        finally:
            os.chdir(original_cwd)

    def test_non_ascii_commit_message_does_not_crash(self, repo: Path):
        # Regression: _run_git used text=True without encoding on Windows,
        # so non-ASCII commit messages (UTF-8) raised UnicodeDecodeError under
        # the default GBK/CP936 locale.
        from austere.core.tools.implementations.git.commands import git_log

        _make_commit(repo, "修复: 中文提交信息")
        result = json.loads(git_log())
        assert any("修复" in entry["subject"] for entry in result)

    def test_body_omitted_by_default(self, repo: Path):
        from austere.core.tools.implementations.git.commands import git_log

        _make_commit(repo, "subject line\n\nbody text here")
        result = json.loads(git_log())
        entry = result[0]
        assert entry["subject"] == "subject line"
        assert "body" not in entry  # key omitted entirely, not nulled

    def test_include_body_returns_body(self, repo: Path):
        from austere.core.tools.implementations.git.commands import git_log

        _make_commit(repo, "subject line\n\nbody text here")
        result = json.loads(git_log(include_body=True))
        assert result[0]["body"] == "body text here"

    def test_grep_matches_body_without_include_body(self, repo: Path):
        # --grep matches the full message on the git side; hiding bodies in
        # the output must not change which commits are returned.
        from austere.core.tools.implementations.git.commands import git_log

        _make_commit(repo, "plain subject\n\ncontains zebra_needle_xyz somewhere")
        result = json.loads(git_log(grep="zebra_needle_xyz"))
        assert len(result) == 1
        assert result[0]["subject"] == "plain subject"
        assert "body" not in result[0]

    def test_oversized_bodies_degrade_to_bodyless_json_with_notice(self, repo: Path):
        from austere.core.tools.implementations.git.commands import _DEGRADE_OUTPUT_CHARS, git_log

        big_body = "body line padding " * 500  # ~9k chars per commit
        for i in range(3):
            _make_commit(repo, f"big body commit {i}\n\n{big_body}")

        result = git_log(include_body=True)

        assert result.startswith("Note: commit bodies omitted")
        assert "max_count" in result
        # Surface-neutral notice: never recommends sibling tools the
        # tool_selection layer may have removed from the surface.
        assert "git_show" not in result
        entries = json.loads(result.partition("\n\n")[2])
        assert isinstance(entries, list)
        assert all("body" not in entry for entry in entries)
        assert len(result) < _DEGRADE_OUTPUT_CHARS

    def test_oversized_bodies_default_output_is_pure_json(self, repo: Path):
        from austere.core.tools.implementations.git.commands import git_log

        big_body = "body line padding " * 500
        for i in range(3):
            _make_commit(repo, f"big body commit {i}\n\n{big_body}")

        result = git_log()

        assert not result.startswith("Note:")
        entries = json.loads(result)
        assert all("body" not in entry for entry in entries)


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
        original_cwd = os.getcwd()
        os.chdir(non_repo)
        try:
            result = git_diff()
            assert result.startswith("Error:")
        finally:
            os.chdir(original_cwd)

    def test_large_multi_file_diff_degrades_to_summary(self, repo: Path):
        from austere.core.tools.implementations.git.commands import _DEGRADE_OUTPUT_CHARS, git_diff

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
        assert len(result) < _DEGRADE_OUTPUT_CHARS

    def test_large_single_file_diff_returned_raw_for_foreground_truncation(self, repo: Path):
        from austere.core.tools.implementations.git.commands import _DEGRADE_OUTPUT_CHARS, git_diff

        (repo / "big.txt").write_text("".join(f"original line {i}\n" for i in range(3000)))
        subprocess.run(["git", "add", "big.txt"], cwd=repo, capture_output=True, check=True)
        _make_commit(repo, "add big file")
        (repo / "big.txt").write_text("".join(f"changed line {i}\n" for i in range(3000)))

        result = git_diff()

        assert "Diff too large for context" not in result
        assert "diff --git" in result
        assert len(result) > _DEGRADE_OUTPUT_CHARS

    def test_stat_mode_returns_file_summary(self, repo: Path):
        from austere.core.tools.implementations.git.commands import git_diff

        for name in ("one.txt", "two.txt"):
            (repo / name).write_text("original\n")
        subprocess.run(["git", "add", "-A"], cwd=repo, capture_output=True, check=True)
        _make_commit(repo, "add files")
        for name in ("one.txt", "two.txt"):
            (repo / name).write_text("changed\n")

        result = git_diff(stat=True)

        assert "File-level summary" in result
        assert "2 files changed" in result
        assert "one.txt" in result
        assert "two.txt" in result
        assert "diff --git" not in result
        assert "@@" not in result

    def test_stat_mode_with_path(self, repo: Path):
        from austere.core.tools.implementations.git.commands import git_diff

        for name in ("one.txt", "two.txt"):
            (repo / name).write_text("original\n")
        subprocess.run(["git", "add", "-A"], cwd=repo, capture_output=True, check=True)
        _make_commit(repo, "add files")
        for name in ("one.txt", "two.txt"):
            (repo / name).write_text("changed\n")

        result = git_diff(path="one.txt", stat=True)

        assert "one.txt" in result
        assert "two.txt" not in result

    def test_stat_mode_with_staged(self, repo: Path):
        from austere.core.tools.implementations.git.commands import git_diff

        (repo / "staged.py").write_text("staged content\n")
        subprocess.run(["git", "add", "staged.py"], cwd=repo, capture_output=True, check=True)

        result = git_diff(staged=True, stat=True)

        assert "staged.py" in result
        assert "diff --git" not in result

    def test_stat_mode_empty_diff_returns_empty(self, repo: Path):
        from austere.core.tools.implementations.git.commands import git_diff

        assert git_diff(stat=True) == ""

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
        original_cwd = os.getcwd()
        os.chdir(non_repo)
        try:
            result = git_show(ref="HEAD")
            assert result.startswith("Error:")
        finally:
            os.chdir(original_cwd)

    def test_large_multi_file_commit_degrades_to_summary(self, repo: Path):
        from austere.core.tools.implementations.git.commands import _DEGRADE_OUTPUT_CHARS, git_show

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
        # Surface-neutral hint: no sibling-tool recommendation.
        assert "git_diff" not in result
        assert len(result) < _DEGRADE_OUTPUT_CHARS

    def test_stat_mode_omits_patch(self, populated_repo: Path):
        from austere.core.tools.implementations.git.commands import git_show

        result = git_show(ref="HEAD", stat=True)

        assert "Author:" in result
        assert "feat: add a.py" in result
        assert "a.py" in result
        assert "diff --git" not in result
        assert "@@" not in result

    def test_stat_mode_skips_degradation(self, repo: Path):
        # Stat output is already summary-shaped: even over the degradation
        # threshold it is returned whole (FOREGROUND persistence is the bound).
        from austere.core.tools.implementations.git.commands import _DEGRADE_OUTPUT_CHARS, git_show

        for i in range(600):
            (repo / f"file_with_a_fairly_long_name_{i:04d}.txt").write_text("x\n")
        subprocess.run(["git", "add", "-A"], cwd=repo, capture_output=True, check=True)
        _make_commit(repo, "add many files")

        result = git_show(ref="HEAD", stat=True)

        assert len(result) > _DEGRADE_OUTPUT_CHARS
        assert "too large for context" not in result
        assert "diff --git" not in result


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
        original_cwd = os.getcwd()
        os.chdir(non_repo)
        try:
            result = git_refs()
            assert result.startswith("Error:")
        finally:
            os.chdir(original_cwd)
