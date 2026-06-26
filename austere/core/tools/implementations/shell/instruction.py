from __future__ import annotations

# Sits in the first-party tool guidance block (58-64) before safety (70).
SHELL_EXECUTION_PRIORITY = 61

_SHELL_EXECUTION_GUIDANCE = """\
Bash/shell execution guidelines (bash/shell are available; use their \
`run_in_background` argument for background commands; bash_output/shell_output \
and bash_kill/shell_kill are available for background tasks):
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
  continuations after that prefix. They only skip manual approval; bash/shell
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
  bash_output/shell_output and stop tasks with bash_kill/shell_kill when needed."""


def shell_execution_instruction(*, priority: int = SHELL_EXECUTION_PRIORITY):
    from austere.core.instructions.model import InstructionSource

    return InstructionSource(
        name="shell_execution",
        content=_SHELL_EXECUTION_GUIDANCE,
        priority=priority,
        source="runtime.shell_execution",
        tags=frozenset({"shell", "execution", "runtime"}),
    )
