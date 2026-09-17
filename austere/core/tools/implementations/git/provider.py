"""Register the five first-party read-only git tools."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from austere.core.tools.contracts.provider import (
    OutputPersistenceKind,
    RiskLevel,
    RiskReason,
    RiskResolution,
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
from austere.core.tools.implementations.shared.path_scope import is_path_inside_any
from austere.core.tools.providers.local import LocalToolProvider

_FOREGROUND_OUTPUT_HANDLING = ToolOutputHandling(OutputPersistenceKind.FOREGROUND)

_REPO_PATH_SCHEMA = {
    "type": "string",
    "description": (
        "Optional path to a directory inside the target git repository. Defaults to the current workspace. "
        "Absolute paths may point to repositories outside the workspace; out-of-workspace access escalates "
        "to approval."
    ),
}


class GitToolset:
    def __init__(self, *, workspace: list[str] | None = None, confine_to_workspace: bool = False):
        self.workspace = [Path(path).expanduser().resolve(strict=False) for path in (workspace or [])]
        if not self.workspace:
            self.workspace = [Path.cwd().resolve()]
        # Strict scope for unattended surfaces (read-only subagent runs): the
        # DISCOVERED git root must also stay inside the workspace, so a
        # workspace nested in a larger repository cannot walk up and expose
        # sibling content. The default keeps the interactive behavior, where
        # operating on the repository that contains the workspace is the
        # normal monorepo-subdirectory workflow.
        self.confine_to_workspace = confine_to_workspace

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
        include_body: bool = False,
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
            include_body=include_body,
            repo_root=str(root),
        )

    def git_diff(
        self,
        repo_path: str = "",
        staged: bool = False,
        from_ref: str = "",
        to_ref: str = "",
        path: str = "",
        stat: bool = False,
    ) -> str:
        try:
            root = self._repo_root(repo_path)
        except GitError as e:
            return f"Error: {e}"
        return git_diff(staged=staged, from_ref=from_ref, to_ref=to_ref, path=path, stat=stat, repo_root=str(root))

    def git_show(self, ref: str, path: str = "", stat: bool = False, repo_path: str = "") -> str:
        try:
            root = self._repo_root(repo_path)
        except GitError as e:
            return f"Error: {e}"
        return git_show(ref=ref, path=path, stat=stat, repo_root=str(root))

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

    def resolve_out_of_scope_risk(self, arguments: dict[str, Any]) -> RiskResolution | None:
        """Escalate a repo_path outside every workspace root to DANGEROUS so it
        needs manual approval; in-scope or absent repo_path falls back to the
        tool's static risk (None). Same rationale as the filesystem resolver:
        an out-of-scope read (READS_FS) would otherwise auto-approve and
        exfiltrate another repository's content — including in read-only
        subagent runs, which have no human to notice.

        By default this judges the argument target, not the discovered git
        root: a workspace that is a subdirectory of a larger repository
        legitimately walks up past the workspace to find its own root. With
        ``confine_to_workspace`` the discovered root is checked too — an
        in-scope target whose repository root lies outside the workspace also
        escalates, closing the walk-up channel for unattended runs.

        Must never raise: the executor's risk-resolution step falls back to
        the static risk on resolver errors (fail-open), so any failure here is
        answered with DANGEROUS instead of an exception.
        """
        target = arguments.get("repo_path")
        start = str(self.workspace[0])  # absent/invalid target = default repo
        if isinstance(target, str) and target:
            try:
                expanded = os.path.expanduser(target)
                if not os.path.isabs(expanded):
                    expanded = os.path.join(start, expanded)
                effective = os.path.realpath(expanded)
                if not is_path_inside_any(effective, [str(root) for root in self.workspace]):
                    return RiskResolution(RiskLevel.DANGEROUS, RiskReason.OUTSIDE_WORKSPACE, effective)
                start = expanded
            except Exception:
                return RiskResolution(RiskLevel.DANGEROUS, target=target)
        if not self.confine_to_workspace:
            return None
        try:
            root = _find_git_root(start)
        except GitError:
            return None  # not a repository: the tool body reports that itself
        except Exception:
            return RiskResolution(RiskLevel.DANGEROUS, target=start)
        try:
            if is_path_inside_any(root, [str(ws) for ws in self.workspace]):
                return None
            return RiskResolution(RiskLevel.DANGEROUS, RiskReason.OUTSIDE_WORKSPACE, str(root))
        except Exception:
            return RiskResolution(RiskLevel.DANGEROUS, target=str(root))


def build_git_provider(*, workspace: list[str] | None = None, confine_to_workspace: bool = False) -> LocalToolProvider:
    toolset = GitToolset(workspace=workspace, confine_to_workspace=confine_to_workspace)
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
        resolve_risk=toolset.resolve_out_of_scope_risk,
        category=ToolCategory.GIT,
        output_handling=_FOREGROUND_OUTPUT_HANDLING,
    )

    # ── git_log ──
    provider.register(
        name="git_log",
        description=(
            "Return structured commit history from a git repository. "
            "Supports filtering by author, message content, date range, "
            "file path, and branch scope. Commit message bodies are omitted "
            "unless include_body is set."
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
                    "description": "Filter commits whose message (subject or body) contains this string.",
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
                "include_body": {
                    "type": "boolean",
                    "description": (
                        "Include each commit's full message body in the output. Default false — "
                        "entries carry hash/author/date/subject only. Prefer git_show <hash> for "
                        "one commit's full message over enabling this for a whole history. If the "
                        "bodied result would be too large for context, bodies are dropped and a "
                        "notice preceding the JSON explains how to re-query."
                    ),
                },
            },
        },
        func=toolset.git_log,
        risk=RiskLevel.READS_FS,
        resolve_risk=toolset.resolve_out_of_scope_risk,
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
                "stat": {
                    "type": "boolean",
                    "description": (
                        "Return a file-level summary (per-file insertions/deletions) instead of "
                        "the patch. Default false. Scout with stat=true, then re-query with "
                        "`path` for a specific file's patch."
                    ),
                },
            },
        },
        func=toolset.git_diff,
        risk=RiskLevel.READS_FS,
        resolve_risk=toolset.resolve_out_of_scope_risk,
        category=ToolCategory.GIT,
        output_handling=_FOREGROUND_OUTPUT_HANDLING,
    )

    # ── git_show ──
    provider.register(
        name="git_show",
        description=(
            "Show a single commit's full metadata (hash, author, date, message), "
            "a file-level stat summary, and its full patch. Equivalent to running "
            "`git show --stat -p <ref>` in the shell. Set stat=true to omit the patch."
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
                "stat": {
                    "type": "boolean",
                    "description": (
                        "Omit the patch: return commit metadata and the file-level stat "
                        "summary only. Default false (full patch included)."
                    ),
                },
            },
            "required": ["ref"],
        },
        func=toolset.git_show,
        risk=RiskLevel.READS_FS,
        resolve_risk=toolset.resolve_out_of_scope_risk,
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
        resolve_risk=toolset.resolve_out_of_scope_risk,
        category=ToolCategory.GIT,
        output_handling=_FOREGROUND_OUTPUT_HANDLING,
    )

    return provider
