# Declared as a namespace: the process-wide task registry is reached through
# the module attribute, so a patch on the module reaches every caller.
from austere.core.tools.implementations.shell import background
from austere.core.tools.implementations.shell.bash_prefix_approval import (
    BASH_APPROVAL_CANCEL_REASON,
    BashApprovalPrefixStore,
    derive_bash_approval_pattern,
)
from austere.core.tools.implementations.shell.instruction import shell_execution_instruction
from austere.core.tools.implementations.shell.provider import build_execution_provider, execution_tool_name

__all__ = [
    "background",
    "BASH_APPROVAL_CANCEL_REASON",
    "BashApprovalPrefixStore",
    "build_execution_provider",
    "derive_bash_approval_pattern",
    "execution_tool_name",
    "shell_execution_instruction",
]
