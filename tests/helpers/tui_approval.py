from __future__ import annotations

from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.flow.policy import PolicySet
from austere.tui.adapter import TerminalAdapter


def _frontend(remember_bash_prefix_callback=None) -> TerminalAdapter:
    return TerminalAdapter(PolicySet(), remember_bash_prefix_callback=remember_bash_prefix_callback)


def _invocation(tool_name: str = "run_bash", arguments=None) -> ToolInvocation:
    return ToolInvocation(
        tool_name=tool_name,
        arguments=arguments or {"command": "echo hi"},
        run_id="run-1",
        node_id="tools",
    )


class _TtyStdin:
    def isatty(self) -> bool:
        return True
