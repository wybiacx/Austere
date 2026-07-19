"""Register the five first-party read-only git tools."""

from __future__ import annotations

from pathlib import Path

from austere.core.tools.contracts.provider import (
    OutputPersistenceKind,
    RiskLevel,
    ToolCategory,
    ToolOutputHandling,
)
from austere.core.tools.implementations.git.commands import (
    GitError,
    _find_git_root,
    git_diff,
    git_log,
    git_refs,
    git_show,
    git_status,
)
from austere.core.tools.providers.local import LocalToolProvider

_FOREGROUND_OUTPUT_HANDLING = ToolOutputHandling(OutputPersistenceKind.FOREGROUND)

_REPO_PATH_SCHEMA = {
    "type": "string",
    "description": (
        "Optional path to a directory inside the target git repository. Defaults to the current workspace. "
        "Absolute paths may point to read-only repositories outside the workspace."
    ),
}


class GitToolset:
    def __init__(self, *, workspace: list[str] | None = None):
        self.workspace = [Path(path).expanduser().resolve(strict=False) for path in (workspace or [])]
        if not self.workspace:
            self.workspace = [Path.cwd().resolve()]

    def git_status(self, repo_path: str = "") -> str:
        try:
            root = self._repo_root(repo_path)
        except GitError as e:
            return f"Error: {e}"
        return git_status(repo_root=str(root))

    def git_log(
        self,
        repo_path: str = "",
        max_count: int = 20,
        ref: str = "HEAD",
        from_ref: str = "",
        to_ref: str = "",
        author: str = "",
        grep: str = "",
        since: str = "",
        until: str = "",
        path: str = "",
        all_branches: bool = False,
    ) -> str:
        try:
            root = self._repo_root(repo_path)
        except GitError as e:
            return f"Error: {e}"
        return git_log(
            max_count=max_count,
            ref=ref,
            from_ref=from_ref,
            to_ref=to_ref,
            author=author,
            grep=grep,
            since=since,
            until=until,
            path=path,
            all_branches=all_branches,
            repo_root=str(root),
        )

    def git_diff(
        self,
        repo_path: str = "",
        staged: bool = False,
        from_ref: str = "",
        to_ref: str = "",
        path: str = "",
    ) -> str:
        try:
            root = self._repo_root(repo_path)
        except GitError as e:
            return f"Error: {e}"
        return git_diff(staged=staged, from_ref=from_ref, to_ref=to_ref, path=path, repo_root=str(root))

    def git_show(self, ref: str, path: str = "", repo_path: str = "") -> str:
        try:
            root = self._repo_root(repo_path)
        except GitError as e:
            return f"Error: {e}"
        return git_show(ref=ref, path=path, repo_root=str(root))

    def git_refs(self, ref_type: str = "all", remote: bool = False, repo_path: str = "") -> str:
        try:
            root = self._repo_root(repo_path)
        except GitError as e:
            return f"Error: {e}"
        return git_refs(ref_type=ref_type, remote=remote, repo_root=str(root))

    def _repo_root(self, repo_path: str = "") -> Path:
        start = self._resolve_repo_path(repo_path) if repo_path else self.workspace[0]
        try:
            root = Path(_find_git_root(start)).resolve(strict=False)
        except GitError:
            raise
        return root

    def _resolve_repo_path(self, repo_path: str) -> Path:
        path = Path(repo_path).expanduser()
        if not path.is_absolute():
            path = self.workspace[0] / path
        resolved = path.resolve(strict=False)
        if not resolved.is_dir():
            raise GitError(f"repo_path '{repo_path}' is not a valid directory.")
        return resolved


def build_git_provider(*, workspace: list[str] | None = None) -> LocalToolProvider:
    toolset = GitToolset(workspace=workspace)
    provider = LocalToolProvider(provider_name="first_party")

    # ── git_status ──
    provider.register(
        name="git_status",
        description=(
            "Show the working tree status of a git repository in structured JSON. "
            "Returns branch info, staged/unstaged/untracked changes, and conflicts."
        ),
        parameters={
            "type": "object",
            "properties": {
                "repo_path": {
                    **_REPO_PATH_SCHEMA,
                },
            },
        },
        func=toolset.git_status,
        risk=RiskLevel.READS_FS,
        category=ToolCategory.GIT,
    )

    # ── git_log ──
    provider.register(
        name="git_log",
        description=(
            "Return structured commit history from a git repository. "
            "Supports filtering by author, message content, date range, "
            "file path, and branch scope."
        ),
        parameters={
            "type": "object",
            "properties": {
                "repo_path": _REPO_PATH_SCHEMA,
                "max_count": {
                    "type": "integer",
                    "description": "Maximum number of commits to return. Default 20, capped at 100.",
                },
                "ref": {
                    "type": "string",
                    "description": "Git revision reference. Default 'HEAD'.",
                },
                "from_ref": {
                    "type": "string",
                    "description": (
                        "Starting ref for a commit range. If set, logs from_ref..to_ref "
                        "(to_ref defaults to HEAD), overriding ref. E.g. from_ref='v0.5.0' "
                        "lists commits added since that tag."
                    ),
                },
                "to_ref": {
                    "type": "string",
                    "description": "Ending ref for the range. Used with from_ref for git log <from>..<to>.",
                },
                "author": {
                    "type": "string",
                    "description": "Filter by author name (substring match).",
                },
                "grep": {
                    "type": "string",
                    "description": "Filter commits whose message contains this string.",
                },
                "since": {
                    "type": "string",
                    "description": "ISO date string, e.g. '2026-01-01'. Only commits after this date.",
                },
                "until": {
                    "type": "string",
                    "description": "ISO date string. Only commits before this date.",
                },
                "path": {
                    "type": "string",
                    "description": "Only commits that touch this file or directory.",
                },
                "all_branches": {
                    "type": "boolean",
                    "description": (
                        "Include all branches. Default false. Ignored when from_ref is set "
                        "(the range already defines the commit set)."
                    ),
                },
            },
        },
        func=toolset.git_log,
        risk=RiskLevel.READS_FS,
        category=ToolCategory.GIT,
        output_handling=_FOREGROUND_OUTPUT_HANDLING,
    )

    # ── git_diff ──
    provider.register(
        name="git_diff",
        description=(
            "Return a unified diff of changes in the git repository. "
            "Supports unstaged, staged, and inter-ref comparison modes. "
            "Equivalent to running `git diff` in the shell."
        ),
        parameters={
            "type": "object",
            "properties": {
                "repo_path": _REPO_PATH_SCHEMA,
                "staged": {
                    "type": "boolean",
                    "description": "Show staged changes (git diff --staged). Default false.",
                },
                "from_ref": {
                    "type": "string",
                    "description": "Starting ref for diff. If to_ref is empty, diff from this ref to working tree.",
                },
                "to_ref": {
                    "type": "string",
                    "description": "Ending ref for diff. Used with from_ref for git diff <from>..<to>.",
                },
                "path": {
                    "type": "string",
                    "description": "Only show changes for this file or directory.",
                },
            },
        },
        func=toolset.git_diff,
        risk=RiskLevel.READS_FS,
        category=ToolCategory.GIT,
        output_handling=_FOREGROUND_OUTPUT_HANDLING,
    )

    # ── git_show ──
    provider.register(
        name="git_show",
        description=(
            "Show a single commit's full metadata (hash, author, date, message) "
            "and its unified diff. Equivalent to running `git show <ref>` in the shell."
        ),
        parameters={
            "type": "object",
            "properties": {
                "repo_path": _REPO_PATH_SCHEMA,
                "ref": {
                    "type": "string",
                    "description": "Commit hash, branch name, tag, or relative ref like HEAD~1.",
                },
                "path": {
                    "type": "string",
                    "description": "Only show changes for this file or directory.",
                },
            },
            "required": ["ref"],
        },
        func=toolset.git_show,
        risk=RiskLevel.READS_FS,
        category=ToolCategory.GIT,
        output_handling=_FOREGROUND_OUTPUT_HANDLING,
    )

    # ── git_refs ──
    provider.register(
        name="git_refs",
        description=(
            "List git branches and/or tags with metadata (current branch, tracking info, ahead/behind counts)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "repo_path": _REPO_PATH_SCHEMA,
                "ref_type": {
                    "type": "string",
                    "enum": ["branches", "tags", "all"],
                    "description": "Which ref types to return. Default 'all'.",
                },
                "remote": {
                    "type": "boolean",
                    "description": "Include remote branches. Default false.",
                },
            },
        },
        func=toolset.git_refs,
        risk=RiskLevel.READS_FS,
        category=ToolCategory.GIT,
    )

    return provider
