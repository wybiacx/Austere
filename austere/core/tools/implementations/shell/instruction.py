from __future__ import annotations

import os
import shutil
import sys

# Sits in the first-party tool guidance block (58-64) before safety (70).
SHELL_EXECUTION_PRIORITY = 61

# Summary-first verification and the expensive-command exception are shared
# verbatim between the POSIX and Windows guidance: they name no platform
# tools, and tests only ever render the current platform's variant, so a
# duplicated copy would drift unseen. The output-shaping bullet stays
# per-platform — its filter examples (tail/head/grep vs
# Select-Object/Select-String) must diverge.
_SUMMARY_FIRST_DIAGNOSIS = """\
- Verify with a summary first; if it fails or is inconclusive, re-run
  narrowed to the failing files, tests, or targets with fuller output
  instead of reading the whole log up front.
- Exception: for expensive or non-repeatable commands, run once directly
  and work from the capped tool output — the cap is a backstop, not the
  default way to manage output size."""

_SHELL_EXECUTION_GUIDANCE_POSIX = f"""\
Bash execution guidelines (bash is available; use its \
`run_in_background` argument for background commands; bash_output \
and bash_kill are available for background tasks):
- Prefer the tool-managed working directory. Use `cd` only when the command
  genuinely needs a different working directory, keep it local to that single
  command, and never prepend `cd <current-workspace>` to workspace-root or git
  commands.
- Avoid newline-separated commands; use `&&` only for dependent steps and use
  separate tool calls for independent work.
- Always provide the required `prefix` argument: the shortest canonical
  command or subcommand prefix, excluding ordinary arguments such as paths or
  filenames. It is only a risk-classification hint, not an approval bypass —
  unknown or mismatched prefixes fall back to the default approval rules.
- Remembered approval prefixes apply when the real command starts with the
  saved command words, including pipelines, redirections, and multi-command
  continuations after that prefix. They only skip manual approval; bash
  hard guards still run before execution. Avoid wrapping a remembered command
  with a leading `cd`, shell function, or launcher if you want the saved
  prefix to match.
- Before running a command that may produce long output (full test suites,
  builds, installers, linters, big diffs or logs), shape the output in the
  command itself: prefer native quiet/summary/filter flags first; if still
  noisy, pipe through a filter that matches the output's structure — tail
  for a trailing summary, head for leading errors, grep/awk/jq to extract
  the relevant lines. Never blind-tail output whose signal may sit earlier.
{_SUMMARY_FIRST_DIAGNOSIS}
- Quote paths that contain spaces.
- Avoid sleep-based waiting when a direct check is available. If a short wait
  is necessary, keep it brief and explain why.
- Background a command (`run_in_background`) only when you do not need it to
  finish before your next action; never append `&` instead. Read output with
  bash_output and stop tasks with bash_kill when needed.
- When a background task exits you are notified automatically (with its exit
  code). Do not call bash_output in a loop just to wait for completion: after
  starting a task, continue other work or end your turn, and read the output
  when the notification arrives or when you need interim progress.
- If you know before launching a command that you cannot continue without its
  result, run it in the foreground with a sufficient timeout instead of
  backgrounding it and waiting. When an already-backgrounded task's result
  becomes necessary, call bash_output once with `wait` (seconds): it blocks
  until the task exits or the wait elapses and returns status plus output in
  one observation. Use one wait instead of chaining several, and
  never use it as a sleep."""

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
- Prefer the tool-managed working directory. Use `cd` only when the command
  genuinely needs a different working directory, keep it local to that single
  command, and never prepend `cd <current-workspace>` to workspace-root or git
  commands.
- Avoid newline-separated commands; {ampersand_usage}
- Always provide the required `prefix` argument: the shortest canonical
  command or subcommand prefix, excluding ordinary arguments such as paths or
  filenames. It is only a risk-classification hint, not an approval bypass —
  unknown or mismatched prefixes fall back to the default approval rules.
- Remembered approval prefixes apply when the real command starts with the
  saved command words, including pipelines, redirections, and multi-command
  continuations after that prefix. They only skip manual approval; shell
  hard guards still run before execution. Avoid wrapping a remembered command
  with a leading `cd` or launcher if you want the saved prefix to match.
- Before running a command that may produce long output (full test suites,
  builds, installers, linters, big diffs or logs), shape the output in the
  command itself: prefer native quiet/summary/filter flags first; if still
  noisy, pipe through a filter that matches the output's structure —
  Select-Object -Last for a trailing summary, Select-Object -First for
  leading errors, Select-String to extract the relevant lines, or
  ConvertFrom-Json piped into property selection (Select-Object
  -ExpandProperty) for JSON. Never keep only the tail when the signal may
  sit earlier.
{summary_first_diagnosis}
- Quote paths that contain spaces.
- Avoid sleep-based waiting when a direct check is available. If a short wait
  is necessary, keep it brief and explain why.
- Background a command (`run_in_background`) only when you do not need it to
  finish before your next action; never append `&` instead. Read output with
  shell_output and stop tasks with shell_kill when needed.
- When a background task exits you are notified automatically (with its exit
  code). Do not call shell_output in a loop just to wait for completion: after
  starting a task, continue other work or end your turn, and read the output
  when the notification arrives or when you need interim progress.
- If you know before launching a command that you cannot continue without its
  result, run it in the foreground with a sufficient timeout instead of
  backgrounding it and waiting. When an already-backgrounded task's result
  becomes necessary, call shell_output once with `wait` (seconds): it blocks
  until the task exits or the wait elapses and returns status plus output in
  one observation. Use one wait instead of chaining several, and
  never use it as a sleep."""

# PowerShell 7+ (pwsh) and cmd both support && / || pipeline-chain operators.
_AMPERSAND_SYNTAX_SUPPORTED = "The `&&`, `||`, and `|` operators work in PowerShell."
_AMPERSAND_USAGE_SUPPORTED = "use `&&` only for dependent steps and use separate tool calls for independent work."

# Windows PowerShell 5.1 does not support && / ||.
_AMPERSAND_SYNTAX_UNSUPPORTED = (
    "`|` works in PowerShell; `&&`/`||` are not supported in Windows PowerShell 5.1 (use `;` or separate tool calls)."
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


def _sandbox_guidance() -> str:
    """Workarounds for running bash inside the OS sandbox.

    The first two preempt the most common in-sandbox dead ends: tools writing
    config under the (write-denied) real HOME, and scaffolders aborting on
    their parent-directory writability probe — neither failure surfaces an
    errno the reactive [sandbox hint] reliably catches, so the guidance must
    land before the first attempt. The environment instruction states only the
    sandbox facts; the "when X fails do Y" advice belongs to this tool's
    guidance.
    """
    # Platform-accurate on purpose: Seatbelt's structural regex also denies
    # creating NEW repos in the workspace; bwrap protects only discovered
    # metadata, so `git init`/`git clone` succeed on Linux — claiming
    # otherwise would push the model into needless sandbox=false approval
    # requests.
    if sys.platform == "darwin":
        new_repo_clause = "creating a new repo in the workspace (git init/clone) also fails; "
    else:
        new_repo_clause = "creating a new repo (git init/clone) works in-sandbox; "
    return (
        "Sandbox notes (bash commands run inside the OS sandbox described in the environment):\n"
        "- HOME points at the real home for reads, but writes under it are denied; common caches "
        "(XDG_CACHE_HOME, npm, yarn) and TMPDIR are already redirected. A tool failing to write "
        "config or state under HOME needs that write redirected per-command via its env var "
        "(e.g. XDG_CONFIG_HOME=/tmp/...) or the sandbox=false escape.\n"
        "- Scaffolding tools (create-next-app and similar) often probe whether the TARGET's parent "
        "directory is writable, and the parent of a workspace root is read-only: scaffold into a "
        "subdirectory of the workspace instead, or into /tmp and copy the result over.\n"
        "- Git metadata (.git) is read-only in the sandbox: git status/log/diff work, but git state "
        "changes on an existing repo (staging, commit, checkout, branch, rebase) fail there; "
        + new_repo_clause
        + "run the failing git operations with the bash sandbox=false escape, which requires "
        "human approval."
    )


def _execution_guidance(*, sandboxed: bool = False) -> str:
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
            summary_first_diagnosis=_SUMMARY_FIRST_DIAGNOSIS,
        )
    guidance = _SHELL_EXECUTION_GUIDANCE_POSIX
    if sandboxed:
        guidance = f"{guidance}\n\n{_sandbox_guidance()}"
    return guidance


def shell_execution_instruction(*, sandboxed: bool = False, priority: int = SHELL_EXECUTION_PRIORITY):
    from austere.core.instructions.model import InstructionSource

    return InstructionSource(
        name="shell_execution",
        content=_execution_guidance(sandboxed=sandboxed),
        priority=priority,
        source="runtime.shell_execution",
        tags=frozenset({"shell", "execution", "runtime"}),
    )
