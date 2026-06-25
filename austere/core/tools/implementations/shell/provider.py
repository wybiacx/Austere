from __future__ import annotations

import os

from austere.core.tools.contracts.metadata import (
    OUTPUT_PERSISTENCE_BACKGROUND,
    OUTPUT_PERSISTENCE_FOREGROUND,
    OUTPUT_PERSISTENCE_KIND,
    TOOL_CATEGORY,
)
from austere.core.tools.contracts.provider import RiskLevel
from austere.core.tools.implementations.shell.command_risk import resolve_bash_risk
from austere.core.tools.providers.local import LocalToolProvider

_CATEGORY_METADATA = {TOOL_CATEGORY: "execution"}
_FOREGROUND_OUTPUT_METADATA = {
    **_CATEGORY_METADATA,
    OUTPUT_PERSISTENCE_KIND: OUTPUT_PERSISTENCE_FOREGROUND,
}
_BACKGROUND_OUTPUT_METADATA = {
    **_CATEGORY_METADATA,
    OUTPUT_PERSISTENCE_KIND: OUTPUT_PERSISTENCE_BACKGROUND,
    "planner_available": False,
}


def build_execution_provider(
    *,
    mode: str,
    workspace: list[str],
    minimal_env: bool = False,
    env_allow: list[str] | None = None,
    trust: bool = False,
) -> LocalToolProvider:
    if os.name == "nt":
        from austere.core.tools.implementations.shell.windows import WindowsExecutionToolset

        toolset = WindowsExecutionToolset(
            mode=mode,
            workspace=workspace,
            minimal_env=minimal_env,
            env_allow=env_allow,
            trust=trust,
            preserve_full_output=True,
        )
        provider = LocalToolProvider(provider_name="first_party")
        provider.register(
            "shell",
            (
                "Execute a Windows shell command from the tool-managed working directory and capture stdout, stderr, "
                "and exit code."
            ),
            _execution_schema(),
            toolset.shell,
            risk=RiskLevel.RUNS_CODE,
            resolve_risk=resolve_bash_risk,
            resolver_only_args=frozenset({"prefix"}),
            metadata=_FOREGROUND_OUTPUT_METADATA,
        )
        provider.register(
            "shell_output",
            "Read new output from a background shell task started with run_in_background.",
            _task_id_schema(),
            toolset.shell_output,
            risk=RiskLevel.READS_FS,
            metadata=_BACKGROUND_OUTPUT_METADATA,
        )
        provider.register(
            "shell_kill",
            "Stop a background shell task started with run_in_background.",
            _task_id_schema(),
            toolset.shell_kill,
            risk=RiskLevel.RUNS_CODE,
            metadata=_CATEGORY_METADATA,
        )
        return provider

    from austere.core.tools.implementations.shell.posix import PosixExecutionToolset

    toolset = PosixExecutionToolset(
        mode=mode,
        workspace=workspace,
        minimal_env=minimal_env,
        env_allow=env_allow,
        trust=trust,
        preserve_full_output=True,
    )
    provider = LocalToolProvider(provider_name="first_party")
    provider.register(
        "bash",
        "Execute a shell command from the tool-managed working directory and capture stdout, stderr, and exit code.",
        _execution_schema(),
        toolset.bash,
        risk=RiskLevel.RUNS_CODE,
        resolve_risk=resolve_bash_risk,
        resolver_only_args=frozenset({"prefix"}),
        metadata=_FOREGROUND_OUTPUT_METADATA,
    )
    provider.register(
        "bash_output",
        "Read new output from a background bash task started with run_in_background.",
        _task_id_schema(),
        toolset.bash_output,
        risk=RiskLevel.READS_FS,
        metadata=_BACKGROUND_OUTPUT_METADATA,
    )
    provider.register(
        "bash_kill",
        "Stop a background bash task started with run_in_background.",
        _task_id_schema(),
        toolset.bash_kill,
        risk=RiskLevel.RUNS_CODE,
        metadata=_CATEGORY_METADATA,
    )
    return provider


def _execution_schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "description": (
                    "Command to execute from the tool-managed working directory. Use paths relative "
                    "to that directory when possible. Quote paths that contain spaces. Avoid "
                    "newline-separated commands. Verify parent directories before creating files or "
                    "directories. Use run_in_background instead of appending '&' for long-running commands. "
                    "For commands expected to use remembered approval prefixes, start the real command with "
                    "the prefix; pipelines, redirections, and multi-command continuations after that prefix "
                    "can still match. Remembered prefixes only skip manual approval, not bash/shell hard "
                    "guards. Leading wrappers such as cd prevent the saved prefix from matching."
                ),
            },
            "explanation": {
                "type": "string",
                "description": (
                    "One short active-voice sentence stating why this command is being run. Use the same "
                    "language as the user's latest request. For complex commands, mention the important "
                    "context or risk."
                ),
            },
            "timeout": {"type": "integer"},
            "run_in_background": {
                "type": "boolean",
                "description": (
                    "Start the command without waiting and return a task id; do not append '&' to the "
                    "command. Read its output with bash_output/shell_output and stop it with "
                    "bash_kill/shell_kill. Use this for long-running processes such as dev servers "
                    "and watchers."
                ),
            },
            "prefix": {
                "type": "string",
                "description": (
                    "Required canonical risk prefix used only for risk classification; it does not guarantee "
                    "approval or auto-approval. Use the shortest recognized command or subcommand prefix, "
                    "excluding ordinary arguments such as program names, package names, branches, paths, "
                    "filenames, or messages. Examples: command='which gcc', prefix='which'; "
                    "command='pip show pytest', prefix='pip show'; command='python --version', "
                    "prefix='python --version'; command='git commit -m fix', prefix='git commit'. "
                    "The system may still require approval based on the resolved risk. "
                    "If unmatched, the command runs with default approval rules."
                ),
            },
        },
        "required": ["command", "explanation", "prefix"],
    }


def _task_id_schema() -> dict:
    return {
        "type": "object",
        "properties": {"task_id": {"type": "string"}},
        "required": ["task_id"],
    }
