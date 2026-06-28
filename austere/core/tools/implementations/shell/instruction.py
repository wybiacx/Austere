from __future__ import annotations

import os
import shutil

# Sits in the first-party tool guidance block (58-64) before safety (70).
SHELL_EXECUTION_PRIORITY = 61

_SHELL_EXECUTION_GUIDANCE_POSIX = """\
Bash execution guidelines (bash is available; use its \
`run_in_background` argument for background commands; bash_output \
and bash_kill are available for background tasks):
- Prefer the tool-managed working directory. Avoid `cd` when a relative path,
  workspace-relative path, or dedicated filesystem tool is sufficient.
- Do not prepend `cd <current-workspace>` before git commands or workspace-root
  commands.
- Use `cd` only when the command genuinely needs a different working directory,
  and keep it local to that single command.
- Avoid newline-separated commands; use `&&` only for dependent steps and use
  separate tool calls for independent work.
- Always provide the required `prefix` argument. Use the shortest canonical
  command or subcommand prefix, excluding ordinary arguments such as paths,
  package names, branches, filenames, and commit messages.
- Treat `prefix` only as a risk-classification hint, not an approval bypass.
  Unknown or mismatched command prefixes fall back to the default approval
  rules.
- Remembered approval prefixes apply when the real command starts with the
  saved command words, including pipelines, redirections, and multi-command
  continuations after that prefix. They only skip manual approval; bash
  hard guards still run before execution. Avoid wrapping remembered commands
  with a leading `cd`, shell function, or launcher if you want the saved prefix
  to match. If output may be long, run the command directly first and inspect
  the capped tool output.
- Quote paths that contain spaces.
- Verify parent directories before creating files or directories.
- Avoid sleep-based waiting when a direct check is available. If a short wait is
  necessary, keep it brief and explain why.
- For dev servers, watchers, and long-running commands, use
  `run_in_background` instead of appending `&`. Read output with
  bash_output and stop tasks with bash_kill when needed."""

_SHELL_EXECUTION_GUIDANCE_WINDOWS = """\
Shell execution guidelines (shell is available; use its \
`run_in_background` argument for background commands; shell_output \
and shell_kill are available for background tasks):
- The `shell` tool runs PowerShell by default (falling back to cmd.exe when
  PowerShell is unavailable), not bash. Use PowerShell/Windows syntax:
  `dir` (not `ls`), `findstr` or `Select-String` (not `grep`),
  `type` or `Get-Content` (not `cat`), `copy` (not `cp`), `move` (not `mv`),
  `del` or `Remove-Item` (not `rm`), `where` (not `which`),
  `New-Item` (not `touch`). `mkdir` creates parent directories by default
  (no `-p` needed) but errors if the directory already exists; use
  `New-Item -ItemType Directory -Force` for idempotent creation.
  {ampersand_syntax}
- Prefer the tool-managed working directory. Avoid `cd` when a relative path,
  workspace-relative path, or dedicated filesystem tool is sufficient.
- Do not prepend `cd <current-workspace>` before git commands or workspace-root
  commands.
- Use `cd` only when the command genuinely needs a different working directory,
  and keep it local to that single command.
- Avoid newline-separated commands; {ampersand_usage}
- Always provide the required `prefix` argument. Use the shortest canonical
  command or subcommand prefix, excluding ordinary arguments such as paths,
  package names, branches, filenames, and commit messages.
- Treat `prefix` only as a risk-classification hint, not an approval bypass.
  Unknown or mismatched command prefixes fall back to the default approval
  rules.
- Remembered approval prefixes apply when the real command starts with the
  saved command words, including pipelines, redirections, and multi-command
  continuations after that prefix. They only skip manual approval; shell
  hard guards still run before execution. Avoid wrapping remembered commands
  with a leading `cd` or launcher if you want the saved prefix to match.
  If output may be long, run the command directly first and inspect the capped
  tool output.
- Quote paths that contain spaces.
- Verify parent directories before creating files or directories.
- Avoid sleep-based waiting when a direct check is available. If a short wait is
  necessary, keep it brief and explain why.
- For dev servers, watchers, and long-running commands, use
  `run_in_background` instead of appending `&`. Read output with
  shell_output and stop tasks with shell_kill when needed."""

# PowerShell 7+ (pwsh) and cmd both support && / || pipeline-chain operators.
_AMPERSAND_SYNTAX_SUPPORTED = "The `&&`, `||`, and `|` operators work in PowerShell."
_AMPERSAND_USAGE_SUPPORTED = (
    "use `&&` only for dependent steps and use separate tool calls for "
    "independent work."
)

# Windows PowerShell 5.1 does not support && / ||.
_AMPERSAND_SYNTAX_UNSUPPORTED = (
    "`|` works in PowerShell; `&&`/`||` are not supported in Windows "
    "PowerShell 5.1 (use `;` or separate tool calls)."
)
_AMPERSAND_USAGE_UNSUPPORTED = (
    "do not use `&&` (unsupported in Windows PowerShell 5.1); use separate "
    "tool calls for dependent and independent work."
)


def _powershell_supports_pipeline_chain() -> bool:
    """Whether the default shell backend supports `&&` / `||` operators.

    Mirrors windows.py `_select_backend`: pwsh (PowerShell 7+) wins over
    powershell.exe (Windows PowerShell 5.1), which lacks pipeline-chain
    operators; cmd (the final fallback) supports them.
    """
    if shutil.which("pwsh"):
        return True
    if shutil.which("powershell.exe"):
        return False
    return True


def _execution_guidance() -> str:
    if os.name == "nt":
        if _powershell_supports_pipeline_chain():
            ampersand_syntax = _AMPERSAND_SYNTAX_SUPPORTED
            ampersand_usage = _AMPERSAND_USAGE_SUPPORTED
        else:
            ampersand_syntax = _AMPERSAND_SYNTAX_UNSUPPORTED
            ampersand_usage = _AMPERSAND_USAGE_UNSUPPORTED
        return _SHELL_EXECUTION_GUIDANCE_WINDOWS.format(
            ampersand_syntax=ampersand_syntax,
            ampersand_usage=ampersand_usage,
        )
    return _SHELL_EXECUTION_GUIDANCE_POSIX


def shell_execution_instruction(*, priority: int = SHELL_EXECUTION_PRIORITY):
    from austere.core.instructions.model import InstructionSource

    return InstructionSource(
        name="shell_execution",
        content=_execution_guidance(),
        priority=priority,
        source="runtime.shell_execution",
        tags=frozenset({"shell", "execution", "runtime"}),
    )
