"""Shared process-output pipeline for the shell execution servers.

Platform-agnostic pieces of bash/shell execution: stream reading, live output
delta emission, output formatting, process polling, and the foreground
poll/timeout loop. Functions here never read platform state ContextVars — the
facades dereference their own state and pass plain values, and pass
platform-specific behavior (Popen construction extras, terminate strategy) as
parameters resolved from the facade module at call time so monkeypatching the
facade names keeps working.
"""

import os
import re
import subprocess
import time

from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.execution_context import emit_tool_output_delta

_MAX_OUTPUT_CHARS = 50_000
_OUTPUT_POLL_SECONDS = 0.05
_TERMINATION_GRACE_SECONDS = 5

# Output signatures of a filesystem write the OS sandbox denied, matched
# against the raw (pre-truncation) output of a sandboxed command that exited
# non-zero. Beyond the errno spellings, tools that pre-probe writability with
# access() (scaffolders like create-next-app) report the denial in their own
# words — "not writable" / "write permissions" — without ever surfacing an
# errno. Those probe phrasings are anchored to a filesystem noun on the same
# line rather than matched bare: the same words describe non-filesystem
# objects (an unwritable stream, a remote bucket or repository ACL) where
# sandbox=false cannot help. Write-FAILURE phrasings ("cannot write",
# "unable to write") stay out entirely: a real denied write almost always
# prints strerror next to them (already matched above), while the bare
# phrases are common in unrelated application errors (encoding failures,
# disk full).
_FS_NOUN = r"\b(?:path|directory|folder|dir|location)\b"
_SANDBOX_DENIAL_PATTERN = re.compile(
    r"permission denied|operation not permitted|read-only file system"
    rf"|{_FS_NOUN}[^\n]{{0,60}}?not writable"
    rf"|write permissions?[^\n]{{0,60}}?{_FS_NOUN}"
    rf"|{_FS_NOUN}[^\n]{{0,60}}?write permissions?"
    r"|\bEACCES\b|\bEPERM\b|\bEROFS\b",
    re.IGNORECASE,
)

# ToolResult.data key marking a suspected sandbox write denial. Persisted with
# the observation/journal (audit-visible) but never projected into the LLM
# message — the model sees only the hint appended to the result text.
SANDBOX_DENIAL_DATA_KEY = "sandbox_denial_suspected"

# Failing tools misdiagnose sandbox write denials as real permission problems
# and print their own repair advice (npm suggests `sudo chown`, etc.), which
# pulls the model into dead-end fix attempts. This hint sits directly next to
# the error — the one place guidance reliably wins over that misdiagnosis.
SANDBOX_DENIAL_HINT = (
    "[sandbox hint] This command exited non-zero inside the OS sandbox and its output matches a "
    "sandbox write denial. A permission or read-only error on a path outside the workspace or the "
    "configured writable roots is the sandbox denying the write, not a real permission problem — "
    "permission-repair suggestions in the output above (sudo/chown/chmod) will not help. Redirect "
    "the write into the workspace or /tmp when possible; a tool that probes its target's PARENT "
    "directory for writability (scaffolders like create-next-app) works when pointed at a "
    "subdirectory of the workspace instead of the workspace root itself. If the operation "
    "genuinely requires host access, re-run this exact command with sandbox=false (requires "
    "human approval)."
)


def detect_sandbox_denial(stdout: str, stderr: str, returncode: int | None) -> bool:
    """Whether a sandboxed command's failure looks like a sandbox write denial.

    Pure string matching on the raw (pre-truncation) output; only non-zero
    exits qualify. Platform-agnostic — the caller decides whether the run was
    actually sandboxed.
    """
    if not returncode:
        return False
    return _SANDBOX_DENIAL_PATTERN.search(f"{stdout}\n{stderr}") is not None


def _wait_after_terminate(proc: subprocess.Popen[str]) -> bool:
    try:
        proc.wait(timeout=_TERMINATION_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        return False
    return True


def _poll_process(proc: subprocess.Popen[str]) -> int | None:
    poll = getattr(proc, "poll", None)
    if poll is not None:
        return poll()
    try:
        proc.wait(timeout=0)
    except subprocess.TimeoutExpired:
        return None
    return proc.returncode


def _read_streams(stdout_file, stderr_file) -> tuple[str, str]:
    stdout_file.flush()
    stderr_file.flush()
    stdout_file.seek(0)
    stderr_file.seek(0)
    return stdout_file.read(), stderr_file.read()


def _read_new_output(stream_file, offset: int) -> tuple[str, int]:
    stream_file.flush()
    stream_file.seek(offset)
    chunk = stream_file.read()
    return chunk, stream_file.tell()


def _emit_new_output(stdout_file, stderr_file, stdout_offset: int, stderr_offset: int) -> tuple[int, int]:
    stdout_chunk, stdout_offset = _read_new_output(stdout_file, stdout_offset)
    if stdout_chunk:
        emit_tool_output_delta("stdout", stdout_chunk)
    stderr_chunk, stderr_offset = _read_new_output(stderr_file, stderr_offset)
    if stderr_chunk:
        emit_tool_output_delta("stderr", stderr_chunk)
    return stdout_offset, stderr_offset


def _format_output(stdout: str, stderr: str, tail: str, *, truncate: bool = True) -> str:
    parts: list[str] = []
    if stdout:
        parts.append(stdout.rstrip())
    if stderr:
        parts.append(f"[stderr]\n{stderr.rstrip()}")
    parts.append(tail)
    output = "\n".join(parts)
    if truncate and len(output) > _MAX_OUTPUT_CHARS:
        output = output[:_MAX_OUTPUT_CHARS] + f"\n[truncated to {_MAX_OUTPUT_CHARS} chars]"
    return output


def run_foreground(
    command_or_argv: str | list[str],
    *,
    cwd: str,
    env: dict[str, str],
    runtime_dir: str,
    timeout: int,
    preserve_full_output: bool,
    popen_extra: dict,
    terminate,
    wait_after_terminate,
    detect_sandbox_denial_enabled: bool = False,
) -> str | ToolResult:
    """Run a command to completion, streaming output deltas and enforcing timeout.

    `terminate` and `wait_after_terminate` come from the calling facade so its
    module globals stay the source of truth (and stay monkeypatchable).

    With `detect_sandbox_denial_enabled` (the facade passes it only for runs
    actually wrapped by the OS sandbox), a non-zero exit whose raw output
    matches a sandbox write denial returns a ToolResult carrying the
    machine-readable marker in `data` and the recovery hint appended to the
    text; every other outcome returns the plain formatted string as before.
    Timeout paths never detect — a timeout is not a write denial.
    """
    stdout_path = os.path.join(runtime_dir, "stdout.txt")
    stderr_path = os.path.join(runtime_dir, "stderr.txt")
    with (
        open(stdout_path, "w+", encoding="utf-8", errors="replace") as stdout_file,
        open(stderr_path, "w+", encoding="utf-8", errors="replace") as stderr_file,
    ):
        proc = subprocess.Popen(
            command_or_argv,
            stdin=subprocess.DEVNULL,
            stdout=stdout_file,
            stderr=stderr_file,
            text=True,
            cwd=cwd,
            env=env,
            **popen_extra,
        )
        deadline = time.monotonic() + timeout
        stdout_offset = 0
        stderr_offset = 0
        while _poll_process(proc) is None:
            stdout_offset, stderr_offset = _emit_new_output(
                stdout_file,
                stderr_file,
                stdout_offset,
                stderr_offset,
            )
            if time.monotonic() >= deadline:
                terminate(proc)
                terminated = wait_after_terminate(proc)
                stdout_offset, stderr_offset = _emit_new_output(
                    stdout_file,
                    stderr_file,
                    stdout_offset,
                    stderr_offset,
                )
                stdout, stderr = _read_streams(stdout_file, stderr_file)
                if terminated:
                    tail = f"[timed out after {timeout}s; process killed]"
                else:
                    tail = f"[timed out after {timeout}s; process could not be terminated]"
                return _format_output(stdout, stderr, tail, truncate=not preserve_full_output)
            time.sleep(min(_OUTPUT_POLL_SECONDS, max(0.0, deadline - time.monotonic())))
        stdout_offset, stderr_offset = _emit_new_output(
            stdout_file,
            stderr_file,
            stdout_offset,
            stderr_offset,
        )
        try:
            proc.wait(timeout=0)
        except subprocess.TimeoutExpired:
            terminate(proc)
            terminated = wait_after_terminate(proc)
            stdout_offset, stderr_offset = _emit_new_output(
                stdout_file,
                stderr_file,
                stdout_offset,
                stderr_offset,
            )
            stdout, stderr = _read_streams(stdout_file, stderr_file)
            if terminated:
                tail = f"[timed out after {timeout}s; process killed]"
            else:
                tail = f"[timed out after {timeout}s; process could not be terminated]"
            return _format_output(stdout, stderr, tail, truncate=not preserve_full_output)

        stdout, stderr = _read_streams(stdout_file, stderr_file)
    formatted = _format_output(
        stdout,
        stderr,
        f"[exit code: {proc.returncode}]",
        truncate=not preserve_full_output,
    )
    if detect_sandbox_denial_enabled and detect_sandbox_denial(stdout, stderr, proc.returncode):
        # Hint goes after the formatted output (and any truncation marker) so
        # it survives the output cap.
        return ToolResult(
            status="ok",
            text=f"{formatted}\n{SANDBOX_DENIAL_HINT}",
            exit_code=proc.returncode,
            data={SANDBOX_DENIAL_DATA_KEY: True},
        )
    return formatted
