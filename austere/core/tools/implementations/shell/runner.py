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
import subprocess
import time

from austere.core.tools.flow.execution_context import emit_tool_output_delta

_MAX_OUTPUT_CHARS = 50_000
_OUTPUT_POLL_SECONDS = 0.05
_TERMINATION_GRACE_SECONDS = 5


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
) -> str:
    """Run a command to completion, streaming output deltas and enforcing timeout.

    `terminate` and `wait_after_terminate` come from the calling facade so its
    module globals stay the source of truth (and stay monkeypatchable).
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
    return _format_output(
        stdout,
        stderr,
        f"[exit code: {proc.returncode}]",
        truncate=not preserve_full_output,
    )
