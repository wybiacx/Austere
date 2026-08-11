"""Git read-only tool implementations.

Shared infrastructure and five first-party git tools:
  git_status  — structured working-tree status
  git_log     — commit history with filters
  git_diff    — unified diff with summary
  git_show    — single-commit detail
  git_refs    — branches and tags
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path


class GitError(Exception):
    """Raised when a git-specific precondition is not met."""


# In-tool degradation threshold for diff-shaped / log outputs. Deliberately
# below the FOREGROUND persistence limit (EXECUTION_CONTEXT_OUTPUT_LIMIT,
# 50_000 in flow/result_preparer.py), which stays as the durable backstop:
# these tools degrade to a summary form well before persistence truncation so
# a full patch or commit-body dump never lands in the LLM context whole.
_DEGRADE_OUTPUT_CHARS = 20_000


def _validate_git_revision_arg(value: str, *, field: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise GitError(f"{field} is required.")
    if cleaned.startswith("-"):
        raise GitError(f"{field} must be a git revision, not a git option.")
    return cleaned


# ── Shared infrastructure ────────────────────────────────────────────────


def _find_git_root(start: str | Path | None = None) -> str:
    """Walk up from *start* to locate the repository root.

    Supports both a bare ``.git`` directory and a worktree ``.git`` file.
    Returns the absolute path to the repository root.

    Raises:
        GitError: no ``.git`` directory or file was found.
    """
    current = Path.cwd().resolve() if start is None else Path(start).expanduser().resolve(strict=False)
    while True:
        git_path = current / ".git"
        if git_path.exists():
            return str(current)
        parent = current.parent
        if parent == current:
            break
        current = parent
    raise GitError("No git repository found in current directory or any parent. Use bash to run `git init` first.")


def _run_git(
    args: list[str],
    *,
    timeout: int = 15,
    cwd: str | None = None,
) -> str:
    """Execute *git* with *args* and return its ``stdout``.

    Errors are returned as human-readable strings so tool callers never crash.
    """
    env = _safe_git_env()
    command = [
        "git",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "diff.external=",
        "-c",
        "core.pager=cat",
        *args,
    ]
    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            cwd=cwd,
            env=env,
        )
    except FileNotFoundError:
        if cwd is not None and not Path(cwd).is_dir():
            return f"Error: working directory does not exist: {cwd}"
        return "Error: git command not found. Install git to use this tool."
    except subprocess.TimeoutExpired:
        return f"Error: git command timed out after {timeout}s."

    stderr = proc.stderr.strip()
    if proc.returncode != 0:
        if "not a git repository" in stderr.lower():
            return (
                "Error: no git repository found in current directory or any parent. Use bash to run `git init` first."
            )
        if "bad revision" in stderr.lower() or "unknown revision" in stderr.lower():
            return f"Error: bad revision — check the ref/commit hash.\n{stderr}"
        if "paths" in stderr.lower() and "did not match" in stderr.lower():
            return f"Error: path not found in the repository.\n{stderr}"
        return f"Error: git command failed.\n{stderr}"

    return proc.stdout


def _safe_git_env() -> dict[str, str]:
    """Return an environment for read-only git tools with external helpers disabled."""
    env = os.environ.copy()
    env["GIT_OPTIONAL_LOCKS"] = "0"
    for key in (
        "GIT_EXTERNAL_DIFF",
        "GIT_DIFF_OPTS",
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_PAGER",
    ):
        env.pop(key, None)
    for key in list(env):
        if key.startswith("GIT_CONFIG_"):
            env.pop(key, None)
    return env


def _parse_git_log_output(stdout: str) -> list[dict[str, str | None]]:
    """Parse NUL-delimited / delimiter-terminated ``git log`` output.

    Expected format (per commit)::

        %H\\0%h\\0%an\\0%ae\\0%aI\\0%s\\0%b\\0--GITLOG--

    The last entry may omit the trailing ``--GITLOG--`` when the commit body
    ends the stream.
    """
    entries: list[dict[str, str | None]] = []
    raw_entries = stdout.split("\0--GITLOG--\n")
    for raw in raw_entries:
        raw = raw.rstrip("\n")  # only remove trailing newlines, keep NULs
        if not raw:
            continue
        fields = raw.split("\0")
        # We need at least 7 fields: hash, short, author, email, date, subject, body
        # The body may be empty (trailing NUL produces an empty string).
        if len(fields) < 6:
            continue
        # Pad with empty strings for any missing fields
        while len(fields) < 7:
            fields.append("")
        entries.append(
            {
                "hash": fields[0] or None,
                "short_hash": fields[1] or None,
                "author": fields[2] or None,
                "author_email": fields[3] or None,
                "date": fields[4] or None,
                "subject": fields[5] or None,
                "body": fields[6].strip() or None,
            }
        )
    return entries


def _strip_bodies(entries: list[dict[str, str | None]]) -> list[dict[str, str | None]]:
    """Return entries with the ``body`` key omitted entirely (not nulled)."""
    return [{key: value for key, value in entry.items() if key != "body"} for entry in entries]


def _json_result(data: object) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)


def _parse_numstat(stdout: str) -> tuple[int, int, int]:
    """Count files, insertions, and deletions in ``--numstat`` output.

    Binary files report ``-`` counts: they add to the file count only.
    Non-numstat lines (e.g. the commit header from ``git show``) are ignored.
    """
    files = 0
    insertions = 0
    deletions = 0
    for line in stdout.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        added, deleted, _path = parts
        if not (added.isdigit() or added == "-") or not (deleted.isdigit() or deleted == "-"):
            continue
        files += 1
        if added.isdigit():
            insertions += int(added)
        if deleted.isdigit():
            deletions += int(deleted)
    return files, insertions, deletions


def _numstat_summary(numstat_out: str) -> tuple[int, str]:
    """Format ``--numstat`` output as the shared file-level summary block.

    Returns the file count alongside the text so callers can fall back to
    raw output when narrowing further is impossible.
    """
    files, insertions, deletions = _parse_numstat(numstat_out)
    text = (
        f"File-level summary ({files} files changed, +{insertions} insertions, -{deletions} deletions):\n"
        f"\n{numstat_out.strip()}"
    )
    return files, text


def _degrade_large_output(
    output: str,
    numstat_cmd: list[str],
    root: str,
    *,
    label: str,
    requery_hint: str,
) -> str:
    """Replace an over-limit diff with a file-level ``--numstat`` summary.

    Falls back to the raw output when the summary command fails or the diff
    touches at most one file (no way to narrow further via ``path``) — the
    FOREGROUND persistence layer then truncates and saves the full text.
    """
    numstat_out = _run_git(numstat_cmd, cwd=root)
    if numstat_out.startswith("Error:"):
        return output
    files, summary = _numstat_summary(numstat_out)
    if files <= 1:
        return output
    return (
        f"{label} too large for context ({len(output)} chars > {_DEGRADE_OUTPUT_CHARS} limit).\n"
        f"{summary}\n"
        f"\n{requery_hint}"
    )


# ── porcelain v2 status parser ───────────────────────────────────────────


def _parse_porcelain_v2(proc_stdout: str) -> str:
    """Parse ``git status --porcelain=v2 -z --branch`` output into structured JSON."""
    branch = "unknown"
    detached = False
    ahead = 0
    behind = 0
    remote: str | None = None
    staged: list[dict[str, str | None]] = []
    unstaged: list[dict[str, str]] = []
    untracked: list[str] = []
    conflicts: list[dict[str, str | None]] = []

    records = proc_stdout.split("\0")
    index = 0
    while index < len(records):
        line = records[index]
        index += 1
        if not line:
            continue

        # Branch header lines.  All #-prefixed lines are branch metadata;
        # unknown # lines fall through safely — they won't match any
        # entry-type prefix (1, 2, ?, u, !) below.
        if line.startswith("# branch.oid "):
            pass  # not needed for structured output
        elif line.startswith("# branch.head "):
            head = line[len("# branch.head ") :]
            if head == "(detached)":
                detached = True
                branch = "(detached)"
            else:
                branch = head
        elif line.startswith("# branch.upstream "):
            remote = line[len("# branch.upstream ") :]
        elif line.startswith("# branch.ab "):
            ab = line[len("# branch.ab ") :]
            m = re.match(r"\+(\d+) -(\d+)", ab)
            if m:
                ahead = int(m.group(1))
                behind = int(m.group(2))

        # Ordinary changed entries
        elif line.startswith("1 "):
            entry = _parse_porcelain_regular(line)
            if entry is None:
                continue
            xy = entry["xy"]
            path = entry["path"]
            if xy[0] != ".":
                staged.append({"path": path, "status": xy[0], "orig_path": entry.get("orig_path")})
            if xy[1] != ".":
                unstaged.append({"path": path, "status": xy[1]})

        # Renamed / copied entries
        elif line.startswith("2 "):
            orig_path = records[index] if index < len(records) else ""
            if index < len(records):
                index += 1
            entry = _parse_porcelain_rename(line, orig_path)
            if entry is None:
                continue
            xy = entry["xy"]
            path = entry["path"]
            orig_path = entry.get("orig_path")
            if xy[0] != ".":
                staged.append({"path": path, "status": xy[0], "orig_path": orig_path})
            if xy[1] != ".":
                unstaged.append({"path": path, "status": xy[1]})

        # Untracked
        elif line.startswith("? "):
            path = line[2:]
            if path:
                untracked.append(path)

        # Ignored — skip
        elif line.startswith("! "):
            pass

        # Unmerged (conflicts)
        elif line.startswith("u "):
            entry = _parse_porcelain_unmerged(line)
            if entry is None:
                continue
            xy = entry["xy"]
            conflicts.append(
                {
                    "path": entry["path"],
                    "ours": xy[0] if xy[0] != "." else None,
                    "theirs": xy[1] if xy[1] != "." else None,
                }
            )

    result: dict = {
        "branch": branch,
        "detached": detached,
        "ahead": ahead,
        "behind": behind,
        "staged": staged,
        "unstaged": unstaged,
        "untracked": untracked,
        "conflicts": conflicts,
    }
    if remote is not None:
        result["remote"] = remote
    else:
        result["remote"] = None
    return _json_result(result)


def _parse_porcelain_regular(line: str) -> dict[str, str | None] | None:
    """Parse a porcelain v2 ``1`` entry emitted with ``-z``.

    Format::

        1 <XY> <sub> <mH> <mI> <mW> <hH> <hI> <path>
    """
    fields = line.split(" ", 8)
    if len(fields) < 9 or fields[0] != "1":
        return None
    xy = fields[1]
    if len(xy) != 2:
        return None
    path = fields[8]
    if not path:
        return None
    return {"xy": xy, "path": path, "orig_path": None}


def _parse_porcelain_rename(line: str, orig_path: str) -> dict[str, str | None] | None:
    """Parse a porcelain v2 ``2`` entry emitted with ``-z``.

    Format::

        2 <XY> <sub> <mH> <mI> <mW> <hH> <hI> <score> <path>\0<origPath>
    """
    fields = line.split(" ", 9)
    if len(fields) < 10 or fields[0] != "2":
        return None
    xy = fields[1]
    if len(xy) != 2:
        return None
    path = fields[9]
    if not path:
        return None
    return {"xy": xy, "path": path, "orig_path": orig_path or None}


def _parse_porcelain_unmerged(line: str) -> dict[str, str | None] | None:
    """Parse a porcelain v2 ``u`` entry emitted with ``-z``."""
    fields = line.split(" ", 10)
    if len(fields) < 11 or fields[0] != "u":
        return None
    xy = fields[1]
    if len(xy) != 2:
        return None
    path = fields[10]
    if not path:
        return None
    return {"xy": xy, "path": path, "orig_path": None}


# ── Tool implementations ──────────────────────────────────────────────────


def git_status(repo_path: str = "", *, repo_root: str = "") -> str:
    """Show working tree status in structured JSON.

    Args:
        repo_path: Optional path to a directory inside a git repository.
                   Defaults to automatic detection from cwd.
    """
    try:
        root = repo_root or repo_path or _find_git_root()
    except GitError as e:
        return f"Error: {e}"

    if (repo_path or repo_root) and not Path(root).is_dir():
        label = "repo_root" if repo_root else "repo_path"
        value = repo_root or repo_path
        return f"Error: {label} '{value}' is not a valid directory."

    proc_stdout = _run_git(
        ["status", "--porcelain=v2", "-z", "--branch"],
        cwd=root,
    )
    if proc_stdout.startswith("Error:"):
        return proc_stdout

    return _parse_porcelain_v2(proc_stdout)


def git_log(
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
    repo_root: str = "",
) -> str:
    """Return structured commit history.

    Args:
        max_count: Maximum commits. Default 20, capped at 100.
        ref: Git revision. Default 'HEAD'.
        from_ref: Starting ref for a commit range. If set, log the range
            from_ref..to_ref (to_ref defaults to HEAD), overriding ref.
        to_ref: Ending ref for the range. Used with from_ref.
        author: Filter by author name (substring).
        grep: Filter by commit message (substring, matches subject and body).
        since: ISO date. Only commits after this date.
        until: ISO date. Only commits before this date.
        path: Only commits touching this file/directory.
        all_branches: Include all branches. Default false. Ignored in range mode
            (when from_ref is set), where the range defines the commit set.
        include_body: Include each commit's full body text. Default false —
            entries carry hash/short_hash/author/author_email/date/subject only.
            When the bodied result would exceed the context threshold, bodies
            are dropped and a plain-text notice precedes the bodyless JSON.
    """
    try:
        root = repo_root or _find_git_root()
    except GitError as e:
        return f"Error: {e}"

    max_count = max(1, min(max_count, 100))

    # Validate ISO dates to prevent injection
    if since and not _looks_like_iso_date(since):
        return "Error: 'since' must be an ISO date string, e.g. '2026-01-01'."
    if until and not _looks_like_iso_date(until):
        return "Error: 'until' must be an ISO date string, e.g. '2026-01-01'."

    # Build format with NUL-delimited fields and a terminator
    format_spec = "%H%x00%h%x00%an%x00%ae%x00%aI%x00%s%x00%b%x00--GITLOG--"

    range_mode = bool(from_ref.strip())
    try:
        if range_mode:
            from_ref = _validate_git_revision_arg(from_ref, field="from_ref")
            to_ref = _validate_git_revision_arg(to_ref, field="to_ref") if to_ref.strip() else "HEAD"
            revision = f"{from_ref}..{to_ref}"
        else:
            revision = _validate_git_revision_arg(ref, field="ref")
    except GitError as e:
        return f"Error: {e}"

    cmd = ["log", f"--format={format_spec}", f"-n{max_count}"]
    if author:
        cmd.extend(["--author", author])
    if grep:
        cmd.extend(["--grep", grep])
    if since:
        cmd.extend(["--since", since])
    if until:
        cmd.extend(["--until", until])
    # --all widens the positive revision set to every ref, which would pull in
    # commits unreachable from to_ref and break the documented from_ref..to_ref
    # range. A range already fully specifies the commit set, so ignore it there.
    if all_branches and not range_mode:
        cmd.append("--all")
    cmd.extend(["--end-of-options", revision])
    if path:
        cmd.extend(["--", path])

    proc_stdout = _run_git(cmd, cwd=root)
    if proc_stdout.startswith("Error:"):
        return proc_stdout

    entries = _parse_git_log_output(proc_stdout)
    if not include_body:
        # Bodyless output over the threshold has nothing left to drop and is
        # returned whole (documented residual; FOREGROUND bounds it past 50k).
        return _json_result(_strip_bodies(entries))
    serialized = _json_result(entries)
    if len(serialized) <= _DEGRADE_OUTPUT_CHARS:
        return serialized
    # Never return truncated/unparseable JSON: drop the bodies and say how to
    # get them back. FOREGROUND persistence remains the backstop for the
    # pathological still-over-limit case. Like every runtime requery hint, the
    # notice stays surface-neutral (self-parameter advice only): tool_selection
    # may subset the git family, and only the instruction layer knows which
    # sibling tools are actually listed. Static schema descriptions keep their
    # cross-tool mentions — they document the default surface.
    notice = (
        f"Note: commit bodies omitted — full git_log output too large for context "
        f"({len(serialized)} chars > {_DEGRADE_OUTPUT_CHARS} limit).\n"
        "Re-query with a lower max_count to read fewer commits with their full messages."
    )
    return f"{notice}\n\n{_json_result(_strip_bodies(entries))}"


def git_diff(
    staged: bool = False,
    from_ref: str = "",
    to_ref: str = "",
    path: str = "",
    stat: bool = False,
    repo_root: str = "",
) -> str:
    """Return a unified diff.

    Equivalent to running ``git diff`` in the shell.

    Args:
        staged: Show staged changes. Default false.
        from_ref: Starting ref. If to_ref is empty, diff from this ref to working tree.
        to_ref: Ending ref. Used with from_ref for ``git diff <from>..<to>``.
        path: Only show changes for this file or directory.
        stat: Return the file-level summary (per-file insertions/deletions)
            instead of the patch, in the same format as the automatic
            large-diff degradation. Default false.
    """
    try:
        root = repo_root or _find_git_root()
    except GitError as e:
        return f"Error: {e}"

    cmd = ["diff", "--no-ext-diff", "--no-textconv"]
    if staged:
        cmd.append("--staged")
    elif from_ref:
        try:
            from_ref = _validate_git_revision_arg(from_ref, field="from_ref")
            to_ref = _validate_git_revision_arg(to_ref, field="to_ref") if to_ref.strip() else ""
        except GitError as e:
            return f"Error: {e}"
        range_spec = f"{from_ref}..{to_ref}" if to_ref else from_ref
        cmd.extend(["--end-of-options", range_spec])
    if path:
        cmd.extend(["--", path])

    if stat:
        # Stat mode never generates the patch just to discard it. The summary
        # is already the degraded form, so no further in-tool degradation
        # applies; FOREGROUND persistence bounds pathological many-file repos.
        numstat_out = _run_git(cmd[:1] + ["--numstat"] + cmd[1:], cwd=root)
        if numstat_out.startswith("Error:") or not numstat_out.strip():
            return numstat_out  # an empty diff stays "" like the non-stat mode
        return _numstat_summary(numstat_out)[1]

    output = _run_git(cmd, cwd=root)
    if output.startswith("Error:") or len(output) <= _DEGRADE_OUTPUT_CHARS:
        return output

    numstat_cmd = cmd[:1] + ["--numstat"] + cmd[1:]
    return _degrade_large_output(
        output,
        numstat_cmd,
        root,
        label="Diff",
        requery_hint="Re-run git_diff with the `path` parameter to view the diff of a specific file.",
    )


def git_show(
    ref: str,
    path: str = "",
    stat: bool = False,
    repo_root: str = "",
) -> str:
    """Show a single commit's metadata, stat summary, and patch.

    Default output is the commit metadata, a file-level stat summary, and the
    full patch — equivalent to ``git show --stat -p <ref>``. With ``stat=True``
    the patch is omitted (``git show --stat <ref>``): metadata and stat summary
    only, for scouting before requesting a specific file via ``path``. Unlike
    ``git_diff``'s stat mode, the summary is git's native ``--stat`` block
    (per-file histogram), not the numstat degradation form.

    Args:
        ref: Commit hash, branch, tag, or relative ref like ``HEAD~1``.
        path: Only show changes for this file or directory.
        stat: Omit the patch: metadata and file-level stat summary only.
            Default false.
    """
    if not ref or not ref.strip():
        return "Error: ref is required."
    try:
        ref = _validate_git_revision_arg(ref, field="ref")
    except GitError as e:
        return f"Error: {e}"

    try:
        root = repo_root or _find_git_root()
    except GitError as e:
        return f"Error: {e}"

    cmd = ["show", "--stat"]
    if not stat:
        cmd.append("-p")
    cmd.extend(["--no-ext-diff", "--no-textconv", "--end-of-options", ref])
    if path:
        cmd.extend(["--", path])

    output = _run_git(cmd, cwd=root)
    # Stat output is already summary-shaped — degrading it to --numstat would
    # not shrink it (same per-file line count); FOREGROUND persistence bounds
    # the pathological many-file case.
    if stat or output.startswith("Error:") or len(output) <= _DEGRADE_OUTPUT_CHARS:
        return output

    # --numstat output keeps the commit header, so metadata survives degradation.
    numstat_cmd = ["show", "--numstat", "--no-ext-diff", "--no-textconv", "--end-of-options", ref]
    if path:
        numstat_cmd.extend(["--", path])
    return _degrade_large_output(
        output,
        numstat_cmd,
        root,
        label="Commit diff",
        requery_hint="Re-run git_show with the `path` parameter to view a specific file.",
    )


def git_refs(
    ref_type: str = "all",
    remote: bool = False,
    repo_root: str = "",
) -> str:
    """List branches and/or tags with metadata.

    Args:
        ref_type: ``"branches"``, ``"tags"``, or ``"all"``. Default ``"all"``.
        remote: Include remote branches. Default false.
    """
    if ref_type not in ("branches", "tags", "all"):
        return "Error: ref_type must be 'branches', 'tags', or 'all'."

    try:
        root = repo_root or _find_git_root()
    except GitError as e:
        return f"Error: {e}"

    result: dict = {}

    if ref_type in ("branches", "all"):
        branch_format = (
            "%(refname:short)%00%(objectname:short)%00%(HEAD)%00%(upstream:short)%00%(upstream:trackshort)%00"
        )
        branch_cmd = ["for-each-ref", f"--format={branch_format}", "refs/heads/"]
        if remote:
            branch_cmd[-1:] = ["refs/heads/", "refs/remotes/"]

        branch_out = _run_git(branch_cmd, cwd=root)
        result["branches"] = _parse_ref_output(branch_out, has_tracking=True)

    if ref_type in ("tags", "all"):
        tag_format = "%(refname:short)%00%(objectname:short)%00"
        tag_cmd = ["for-each-ref", f"--format={tag_format}", "refs/tags/"]
        tag_out = _run_git(tag_cmd, cwd=root)
        result["tags"] = _parse_ref_output(tag_out, has_tracking=False)

    return _json_result(result)


def _parse_ref_output(stdout: str, *, has_tracking: bool) -> list[dict]:
    """Parse NUL-delimited ``git for-each-ref`` output."""
    refs: list[dict] = []
    if stdout.startswith("Error:"):
        return refs
    for line in stdout.strip().split("\n"):
        if not line.strip():
            continue
        fields = line.split("\0")
        # The format string has a trailing NUL, producing a final empty field.
        if fields and fields[-1] == "":
            fields.pop()
        if has_tracking and len(fields) >= 5:
            ahead_behind = _parse_trackshort(fields[4] if len(fields) > 4 else "")
            refs.append(
                {
                    "name": fields[0],
                    "hash": fields[1],
                    "current": fields[2] == "*",
                    "tracking": fields[3] if fields[3] else None,
                    "ahead": ahead_behind[0],
                    "behind": ahead_behind[1],
                }
            )
        elif not has_tracking and len(fields) >= 2:
            refs.append({"name": fields[0], "hash": fields[1]})
    return refs


def _parse_trackshort(trackshort: str) -> tuple[int, int]:
    """Parse ``[ahead N, behind M]`` from ``%(upstream:trackshort)``."""
    if not trackshort or trackshort.strip() == "":
        return (0, 0)
    m = re.match(r"\[ahead\s+(\d+)(?:,\s*behind\s+(\d+))?\]", trackshort.strip())
    if m:
        return (int(m.group(1)), int(m.group(2) or 0))
    m = re.match(r"\[behind\s+(\d+)\]", trackshort.strip())
    if m:
        return (0, int(m.group(1)))
    return (0, 0)


# ── Helpers ────────────────────────────────────────────────────────────────


def _looks_like_iso_date(value: str) -> bool:
    """Return True if *value* resembles an ISO 8601 date string."""
    return bool(re.match(r"^\d{4}-\d{2}-\d{2}", value.strip()))
