from __future__ import annotations

import os

from austere.core.tools.contracts.preview import ToolPreflight
from austere.core.tools.contracts.provider import (
    OutputPersistenceKind,
    RiskLevel,
    ToolCategory,
    ToolOutputHandling,
    ToolPlanning,
)
from austere.core.tools.implementations.shell.background import MAX_WAIT_SECONDS
from austere.core.tools.implementations.shell.command_risk import resolve_bash_risk
from austere.core.tools.providers.local import LocalToolProvider

_FOREGROUND_OUTPUT_HANDLING = ToolOutputHandling(OutputPersistenceKind.FOREGROUND)
_BACKGROUND_OUTPUT_HANDLING = ToolOutputHandling(OutputPersistenceKind.BACKGROUND)
_PLANNING_UNAVAILABLE = ToolPlanning(available=False)


def execution_tool_name() -> str:
    """The platform's foreground execution tool name.

    Registration below uses this same function, so predictions made against
    it (e.g. deriving whether a ToolSelection lists the execution tool)
    cannot drift from the registered name.
    """
    return "shell" if os.name == "nt" else "bash"


def _preflight_bash(**arguments) -> ToolPreflight:
    sandbox = arguments.get("sandbox", True)
    if type(sandbox) is not bool:
        return ToolPreflight(
            tool="bash",
            status="invalid",
            message="Error: sandbox must be a boolean",
        )
    return ToolPreflight(tool="bash", status="ok")


def build_execution_provider(
    *,
    mode: str,
    workspace: list[str],
    minimal_env: bool = False,
    env_allow: list[str] | None = None,
    sandbox_writable: list[str] | None = None,
) -> LocalToolProvider:
    # sandbox_writable is accepted but unused on Windows: the Windows shell has
    # no sandbox mode, so there is no write boundary to widen.
    if os.name == "nt":
        from austere.core.tools.implementations.shell.windows import WindowsExecutionToolset

        toolset = WindowsExecutionToolset(
            mode=mode,
            workspace=workspace,
            minimal_env=minimal_env,
            env_allow=env_allow,
            preserve_full_output=True,
        )
        provider = LocalToolProvider(provider_name="first_party")
        provider.register(
            execution_tool_name(),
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
            "Read new output from a background shell task started with run_in_background. "
            "Task exits are announced automatically — call this to read output, not to poll for completion; "
            "when you must have the result before continuing, block once with `wait`.",
            _task_id_schema(include_wait=True),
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
            # Zero-approval: ownership is enforced in the implementation — it
            # only stops tasks this run started via run_in_background.
            risk=RiskLevel.MANAGES_PROCESS,
            category=ToolCategory.EXECUTION,
            planning=_PLANNING_UNAVAILABLE,
        )
        return provider

    from austere.core.tools.implementations.shell.posix import PosixExecutionToolset

    toolset = PosixExecutionToolset(
        mode=mode,
        workspace=workspace,
        minimal_env=minimal_env,
        env_allow=env_allow,
        preserve_full_output=True,
        sandbox_writable=sandbox_writable,
    )
    provider = LocalToolProvider(provider_name="first_party")
    provider.register(
        execution_tool_name(),
        "Execute a shell command from the tool-managed working directory and capture stdout, stderr, and exit code.",
        _execution_schema(include_sandbox=mode == "sandbox"),
        toolset.bash,
        risk=RiskLevel.RUNS_CODE,
        preflight=_preflight_bash,
        resolve_risk=resolve_bash_risk,
        resolver_only_args=frozenset({"prefix"}),
        category=ToolCategory.EXECUTION,
        output_handling=_FOREGROUND_OUTPUT_HANDLING,
    )
    provider.register(
        "bash_output",
        "Read new output from a background bash task started with run_in_background. "
        "Task exits are announced automatically — call this to read output, not to poll for completion; "
        "when you must have the result before continuing, block once with `wait`.",
        _task_id_schema(include_wait=True),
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
        # Zero-approval: ownership is enforced in the implementation — it
        # only stops tasks this run started via run_in_background.
        risk=RiskLevel.MANAGES_PROCESS,
        category=ToolCategory.EXECUTION,
        planning=_PLANNING_UNAVAILABLE,
    )
    return provider


def _execution_schema(*, include_sandbox: bool = False) -> dict:
    if os.name == "nt":
        hard_guard_term = "shell"
        output_tool = "shell_output"
        kill_tool = "shell_kill"
    else:
        hard_guard_term = "bash"
        output_tool = "bash_output"
        kill_tool = "bash_kill"
    schema = {
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "description": (
                    "Command to execute from the tool-managed working directory. Use paths relative "
                    "to that directory when possible. Quote paths that contain spaces. Avoid "
                    "newline-separated commands. Verify parent directories before creating files or "
                    "directories. Never use shell-level backgrounding (`&`) inside the command; use the "
                    "run_in_background parameter instead. "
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
                "default": 30,
                "minimum": 1,
                "maximum": 600,
                "description": (
                    "Maximum execution time in seconds (default 30, capped at 600). On timeout the process is killed "
                    "and any captured output is returned with a timeout marker. For commands likely to exceed 30 "
                    "seconds, set an explicit larger timeout such as 300 or 600. Prefer a generous foreground timeout "
                    "over run_in_background when your next step depends on the result."
                ),
            },
            "run_in_background": {
                "type": "boolean",
                "description": (
                    "Set this to true only when you do not need the command to finish before your next action — "
                    "processes that do not exit on their own (dev servers, watchers) or work you will check on later. "
                    "If your next step depends on the result, run it in the foreground with a sufficient timeout "
                    "instead — a generous timeout costs nothing when the command finishes early. Pass the command "
                    "normally; do not use shell-level backgrounding inside the command. Read its output with "
                    f"{output_tool} and stop it with {kill_tool}. "
                    "You are notified automatically when the task exits (with its exit code) — do not poll "
                    f"{output_tool} in a loop just to wait for completion."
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
    if include_sandbox:
        schema["properties"]["sandbox"] = {
            "type": "boolean",
            "default": True,
            "description": (
                "Keep true (default). Set false only when the requested operation genuinely requires host "
                "access and cannot be completed inside the OS sandbox — e.g. to write outside the workspace, "
                "modify Git metadata, or change user/global/system state. A command that fails inside the "
                "sandbox with permission-denied / read-only errors on paths outside the workspace is a "
                "sandbox write denial — that IS a case of genuinely requiring host access (ignore "
                "permission-repair suggestions in its output such as sudo/chown/chmod). This requests a "
                "one-command sandbox escape, is treated as DANGEROUS, and requires human approval. Do not "
                "use it merely for convenience, to bypass a failure not caused by the sandbox, or when a "
                "sandbox-compatible alternative exists."
            ),
        }
    return schema


def _task_id_schema(*, include_wait: bool = False) -> dict:
    schema = {
        "type": "object",
        "properties": {"task_id": {"type": "string"}},
        "required": ["task_id"],
    }
    if include_wait:
        schema["properties"]["wait"] = {
            "type": "integer",
            "default": 0,
            "minimum": 0,
            "maximum": MAX_WAIT_SECONDS,
            "description": (
                "Seconds to block waiting for the task to exit before returning (default 0: return the "
                f"current snapshot immediately, capped at {MAX_WAIT_SECONDS}). With a positive value the call "
                "returns as soon as the task exits, or after the wait elapses with the task still running. "
                "Use one wait when you genuinely need the result before continuing; do not chain waits as a "
                "poll loop — a task that outlives the wait announces its own exit."
            ),
        }
    return schema
