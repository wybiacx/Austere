from __future__ import annotations

import os

from austere.core.tools.contracts.provider import (
    OutputPersistenceKind,
    RiskLevel,
    ToolCategory,
    ToolOutputHandling,
    ToolPlanning,
)
from austere.core.tools.implementations.shell.command_risk import resolve_bash_risk
from austere.core.tools.providers.local import LocalToolProvider

_FOREGROUND_OUTPUT_HANDLING = ToolOutputHandling(OutputPersistenceKind.FOREGROUND)
_BACKGROUND_OUTPUT_HANDLING = ToolOutputHandling(OutputPersistenceKind.BACKGROUND)
_PLANNING_UNAVAILABLE = ToolPlanning(available=False)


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
            category=ToolCategory.EXECUTION,
            output_handling=_FOREGROUND_OUTPUT_HANDLING,
        )
        provider.register(
            "shell_output",
            "Read new output from a background shell task started with run_in_background.",
            _task_id_schema(),
            toolset.shell_output,
            risk=RiskLevel.READS_FS,
            category=ToolCategory.EXECUTION,
            planning=_PLANNING_UNAVAILABLE,
            output_handling=_BACKGROUND_OUTPUT_HANDLING,
        )
        provider.register(
            "shell_kill",
            "Stop a background shell task started with run_in_background.",
            _task_id_schema(),
            toolset.shell_kill,
            risk=RiskLevel.RUNS_CODE,
            category=ToolCategory.EXECUTION,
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
        category=ToolCategory.EXECUTION,
        output_handling=_FOREGROUND_OUTPUT_HANDLING,
    )
    provider.register(
        "bash_output",
        "Read new output from a background bash task started with run_in_background.",
        _task_id_schema(),
        toolset.bash_output,
        risk=RiskLevel.READS_FS,
        category=ToolCategory.EXECUTION,
        planning=_PLANNING_UNAVAILABLE,
        output_handling=_BACKGROUND_OUTPUT_HANDLING,
    )
    provider.register(
        "bash_kill",
        "Stop a background bash task started with run_in_background.",
        _task_id_schema(),
        toolset.bash_kill,
        risk=RiskLevel.RUNS_CODE,
        category=ToolCategory.EXECUTION,
    )
    return provider


def _execution_schema() -> dict:
    if os.name == "nt":
        hard_guard_term = "shell"
        output_tool = "shell_output"
        kill_tool = "shell_kill"
    else:
        hard_guard_term = "bash"
        output_tool = "bash_output"
        kill_tool = "bash_kill"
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
                    f"can still match. Remembered prefixes only skip manual approval, not {hard_guard_term} hard "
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
            "timeout": {
                "type": "integer",
                "description": (
                    "Maximum execution time in seconds (default 30, capped at 600). On timeout the process is killed "
                    "and any captured output is returned with a timeout marker."
                ),
            },
            "run_in_background": {
                "type": "boolean",
                "description": (
                    "Start the command without waiting and return a task id; do not append '&' to the "
                    f"command. Read its output with {output_tool} and stop it with "
                    f"{kill_tool}. Use this for long-running processes such as dev servers "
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
