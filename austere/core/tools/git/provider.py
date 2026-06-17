"""Register the five first-party read-only git tools."""

from __future__ import annotations

from austere.core.tools.git.commands import (
    git_diff,
    git_log,
    git_refs,
    git_show,
    git_status,
)
from austere.core.tools.providers.base import RiskLevel
from austere.core.tools.providers.local import LocalToolProvider


def build_git_provider() -> LocalToolProvider:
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
                    "type": "string",
                    "description": (
                        "Optional path to a directory within the git repository. "
                        "Defaults to automatic detection from current working directory."
                    ),
                },
            },
        },
        func=git_status,
        risk=RiskLevel.READS_FS,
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
                "max_count": {
                    "type": "integer",
                    "description": "Maximum number of commits to return. Default 20, capped at 100.",
                },
                "ref": {
                    "type": "string",
                    "description": "Git revision reference. Default 'HEAD'.",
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
                    "description": "Include all branches. Default false.",
                },
            },
        },
        func=git_log,
        risk=RiskLevel.READS_FS,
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
        func=git_diff,
        risk=RiskLevel.READS_FS,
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
        func=git_show,
        risk=RiskLevel.READS_FS,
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
        func=git_refs,
        risk=RiskLevel.READS_FS,
    )

    return provider
