from __future__ import annotations

from collections.abc import Collection

from austere.core.instructions.model import InstructionSource
from austere.core.tools.implementations.filesystem import (
    filesystem_read_instruction,
    filesystem_write_instruction,
)
from austere.core.tools.implementations.git import git_tools_instruction
from austere.core.tools.implementations.reminder import REMINDER_TOOL_NAMES, reminder_tools_instruction
from austere.core.tools.implementations.shell import shell_execution_instruction
from austere.core.tools.implementations.tasks import task_tools_instruction
from austere.core.tools.implementations.user_question import ask_user_question_instruction
from austere.core.tools.implementations.web import web_tools_instruction

# Full first-party name set per guidance family. A family's guidance is
# injected when any member is listed (requires-any); the read and git
# guidance additionally render their tool enumerations from the surviving
# names, so a partially listed family never claims absent members. The
# write/web/task families are semantic units (their guidance is workflow
# prose over the whole family) and keep the whole block deliberately — an
# invoke on a filtered member is caught by the listing-layer deny. The
# search tool registers as rg OR grep depending on the host, so both names
# anchor.
FILESYSTEM_READ_TOOLS = frozenset({"read_file", "list_directory", "find_files", "rg", "grep", "file_info"})
FILESYSTEM_WRITE_TOOLS = frozenset({"write_file", "update_file"})
GIT_TOOL_NAMES = frozenset({"git_status", "git_log", "git_diff", "git_show", "git_refs"})
# The platform registers exactly one of bash/shell (see execution_tool_name);
# both names are anchored here so the mapping stays platform-static.
EXECUTION_TOOL_NAMES = frozenset({"bash", "shell"})
WEB_TOOL_NAMES = frozenset({"web_search", "web_fetch"})
TASK_TOOL_NAMES = frozenset({"task_create", "task_list", "task_get", "task_update"})


def first_party_tool_instruction_sources(
    tool_names: Collection[str], *, sandboxed: bool = False
) -> tuple[InstructionSource, ...]:
    """Tool guidance derived from a surface's actually-listed tool names.

    Capability honesty: each guidance block is injected only when one of its
    family's tools is listed on the surface, and the read/git guidance
    renders its tool enumeration from the surviving names, so guidance never
    claims a tool a ToolSelection (or a mode's tool scope) removed. The
    read/git guidance also switches to an execution-less variant when no
    bash/shell is listed — those surfaces (plan mode, the explorer subagent)
    must not be pointed at a shell fallback or approval/sandbox machinery
    they do not have.

    ``sandboxed`` appends the sandbox workaround notes to the shell guidance;
    callers derive it from the effective tool mode so the environment facts
    and the shell workarounds can never disagree.
    """

    names = set(tool_names)
    execution_available = bool(names & EXECUTION_TOOL_NAMES)
    sources: list[InstructionSource] = []
    read_present = names & FILESYSTEM_READ_TOOLS
    if read_present:
        sources.append(filesystem_read_instruction(tool_names=read_present, execution_available=execution_available))
    git_present = names & GIT_TOOL_NAMES
    if git_present:
        sources.append(git_tools_instruction(tool_names=git_present, execution_available=execution_available))
    if "ask_user_question" in names:
        sources.append(ask_user_question_instruction())
    if names & FILESYSTEM_WRITE_TOOLS:
        sources.append(filesystem_write_instruction())
    if execution_available:
        sources.append(shell_execution_instruction(sandboxed=sandboxed))
    if names & WEB_TOOL_NAMES:
        sources.append(web_tools_instruction())
    if names & TASK_TOOL_NAMES:
        sources.append(task_tools_instruction())
    if names & REMINDER_TOOL_NAMES:
        sources.append(reminder_tools_instruction(names))
    return tuple(sources)
