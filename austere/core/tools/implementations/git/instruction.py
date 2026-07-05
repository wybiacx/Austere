from __future__ import annotations

from austere.core.instructions.model import InstructionSource

GIT_TOOLS_PRIORITY = 59

_GIT_TOOLS_GUIDANCE = """\
Git tool guidance:
- For read-only git inspection, prefer git_status, git_log, git_diff, git_show,
  and git_refs over raw git commands in bash/shell.
- Use bash/shell for git only when the dedicated git tools do not cover the
  needed operation.
- Mutating git actions such as staging, committing, pushing, branch deletion, or
  history rewriting still require the shell/approval path.
- Large git_diff/git_show output degrades to a file-level summary; re-query
  with the `path` parameter to view specific files instead of requesting the
  full diff again.
- Do not describe the read-only git tools as interfaces for staging, committing,
  pushing, or other mutating git operations."""


def git_tools_instruction(*, priority: int = GIT_TOOLS_PRIORITY) -> InstructionSource:
    return InstructionSource(
        name="git_tools",
        content=_GIT_TOOLS_GUIDANCE,
        priority=priority,
        source="runtime.git_tools",
        tags=frozenset({"git", "runtime"}),
    )
