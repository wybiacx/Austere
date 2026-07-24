from __future__ import annotations

from austere.core.instructions.model import InstructionSource
from austere.core.tools.implementations.filesystem import (
    filesystem_read_instruction,
    filesystem_write_instruction,
)
from austere.core.tools.implementations.git import git_tools_instruction
from austere.core.tools.implementations.shell import shell_execution_instruction
from austere.core.tools.implementations.tasks import task_tools_instruction
from austere.core.tools.implementations.user_question import ask_user_question_instruction
from austere.core.tools.implementations.web import web_tools_instruction


def shared_first_party_tool_instruction_sources() -> tuple[InstructionSource, ...]:
    """Tool guidance safe to inject into both planner and ReAct contexts."""

    return (
        filesystem_read_instruction(),
        git_tools_instruction(),
        ask_user_question_instruction(),
    )


def react_execution_tool_instruction_sources(*, sandboxed: bool = False) -> tuple[InstructionSource, ...]:
    """Tool guidance for capabilities denied in planner mode.

    ``sandboxed`` appends the sandbox workaround notes to the shell guidance;
    callers derive it from the effective tool mode so the environment facts
    and the shell workarounds can never disagree.
    """

    return (
        filesystem_write_instruction(),
        shell_execution_instruction(sandboxed=sandboxed),
        web_tools_instruction(),
        task_tools_instruction(),
    )
