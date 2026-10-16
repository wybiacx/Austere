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
from dataclasses import dataclass

from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.execution_context import emit_tool_output_delta

_MAX_OUTPUT_CHARS = 50_000
_OUTPUT_POLL_SECONDS = 0.05
_TERMINATION_GRACE_SECONDS = 5
_MAX_UTF8_SEQUENCE = 4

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


def _incomplete_utf8_tail(data: bytes) -> int:
    """How many trailing bytes of `data` start a UTF-8 sequence that is not complete.

    Scans back at most `_MAX_UTF8_SEQUENCE - 1` bytes for the sequence's lead
    byte; anything longer ago is either complete or invalid, and invalid bytes
    are left to the decoder's replacement handling.
    """
    for back in range(1, min(_MAX_UTF8_SEQUENCE - 1, len(data)) + 1):
        byte = data[-back]
        if byte < 0x80:
            return 0
        if byte >= 0xC0:
            expected = 4 if byte >= 0xF0 else 3 if byte >= 0xE0 else 2
            return back if back < expected else 0
    return 0


OUTPUT_ENCODING_DATA_KEY = "invalid_utf8_output"
OUTPUT_ENCODING_HINT = (
    "[encoding warning] Output contains invalid UTF-8 bytes; some characters were replaced. "
    "Configure the command to write UTF-8. The process exit code is unchanged."
)


@dataclass
class OutputEncodingDiagnostics:
    invalid_utf8: bool = False


def _encoding_result(
    text: str, diagnostics: OutputEncodingDiagnostics | None, *, exit_code: int | None = None
) -> str | ToolResult:
    if diagnostics is None or not diagnostics.invalid_utf8:
        return text
    return ToolResult(
        status="ok",
        text=f"{text}\n{OUTPUT_ENCODING_HINT}",
        exit_code=exit_code,
        data={OUTPUT_ENCODING_DATA_KEY: True},
    )


def decode_stream_chunk(
    data: bytes, *, flush_partial: bool, diagnostics: OutputEncodingDiagnostics | None = None
) -> tuple[str, int]:
    """Decode the part of `data` that ends on a character and line boundary.

    Returns the text and how many bytes it consumed, with line endings
    normalized to `\\n` — the universal-newline translation these readers used
    to get from text mode, kept because live output displays normalize too
    and a bare `\\r` in a committed block overwrites the line in the terminal.

    Two kinds of tail are held back rather than decoded, because both are
    ambiguous until the next write arrives and text-mode reads get them wrong:
    an incomplete multi-byte character (`read()` decodes with `final=True`, so
    the tail becomes U+FFFD, the position advances past it, and the rest of the
    character arrives orphaned) and a trailing `\\r` (translating it now would
    turn a CRLF split across two reads into two newlines). Holding them back
    keeps all state in the byte offset, so the next read resolves both.

    `flush_partial` decodes the remainder as-is: the writer is gone, so an
    ambiguous tail will never be resolved.
    """
    if not data:
        return "", 0
    if not flush_partial:
        held = _incomplete_utf8_tail(data) or (1 if data.endswith(b"\r") else 0)
        if held:
            data = data[:-held]
    try:
        text = data.decode("utf-8", errors="strict" if diagnostics is not None else "replace")
    except UnicodeDecodeError:
        diagnostics.invalid_utf8 = True
        text = data.decode("utf-8", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n"), len(data)


def _read_stream_bytes(stream_file, offset: int) -> bytes:
    """Bytes written to `stream_file` since `offset`.

    Reads bytes: offsets stay plain byte positions (a text wrapper's tell() is
    an opaque cookie) and decoding stays ours to control.

    Reads through a handle of its own, never `stream_file` itself: the child
    writes through a descriptor sharing that file offset, so seeking it would
    move the child's write position back and its next write would overwrite
    output. The background reader opens per read for the same reason.
    """
    with open(stream_file.name, "rb") as reader:
        reader.seek(offset)
        return reader.read()


def _read_streams(stdout_file, stderr_file, *, diagnostics: OutputEncodingDiagnostics | None = None) -> tuple[str, str]:
    # The whole file is there, so nothing is ambiguous: decode and normalize it
    # all, the same treatment the incremental reads gave it.
    stdout, _ = decode_stream_chunk(_read_stream_bytes(stdout_file, 0), flush_partial=True, diagnostics=diagnostics)
    stderr, _ = decode_stream_chunk(_read_stream_bytes(stderr_file, 0), flush_partial=True, diagnostics=diagnostics)
    return stdout, stderr


def _read_new_output(
    stream_file, offset: int, *, flush_partial: bool = False, diagnostics: OutputEncodingDiagnostics | None = None
) -> tuple[str, int]:
    data = _read_stream_bytes(stream_file, offset)
    chunk, consumed = decode_stream_chunk(data, flush_partial=flush_partial, diagnostics=diagnostics)
    return chunk, offset + consumed


def _emit_new_output(
    stdout_file,
    stderr_file,
    stdout_offset: int,
    stderr_offset: int,
    *,
    flush_partial: bool = False,
    diagnostics: OutputEncodingDiagnostics | None = None,
) -> tuple[int, int]:
    stdout_chunk, stdout_offset = _read_new_output(
        stdout_file, stdout_offset, flush_partial=flush_partial, diagnostics=diagnostics
    )
    if stdout_chunk:
        emit_tool_output_delta("stdout", stdout_chunk)
    stderr_chunk, stderr_offset = _read_new_output(
        stderr_file, stderr_offset, flush_partial=flush_partial, diagnostics=diagnostics
    )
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
    warn_invalid_utf8: bool = False,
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
    diagnostics = OutputEncodingDiagnostics() if warn_invalid_utf8 else None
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
                diagnostics=diagnostics,
            )
            if time.monotonic() >= deadline:
                terminate(proc)
                terminated = wait_after_terminate(proc)
                # Writer is gone: a still-incomplete tail will never be
                # completed, so let the live stream show it as-is.
                stdout_offset, stderr_offset = _emit_new_output(
                    stdout_file,
                    stderr_file,
                    stdout_offset,
                    stderr_offset,
                    flush_partial=True,
                    diagnostics=diagnostics,
                )
                stdout, stderr = _read_streams(stdout_file, stderr_file, diagnostics=diagnostics)
                if terminated:
                    tail = f"[timed out after {timeout}s; process killed]"
                else:
                    tail = f"[timed out after {timeout}s; process could not be terminated]"
                return _encoding_result(
                    _format_output(stdout, stderr, tail, truncate=not preserve_full_output), diagnostics
                )
            time.sleep(min(_OUTPUT_POLL_SECONDS, max(0.0, deadline - time.monotonic())))
        stdout_offset, stderr_offset = _emit_new_output(
            stdout_file,
            stderr_file,
            stdout_offset,
            stderr_offset,
            flush_partial=True,
            diagnostics=diagnostics,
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
                flush_partial=True,
                diagnostics=diagnostics,
            )
            stdout, stderr = _read_streams(stdout_file, stderr_file, diagnostics=diagnostics)
            if terminated:
                tail = f"[timed out after {timeout}s; process killed]"
            else:
                tail = f"[timed out after {timeout}s; process could not be terminated]"
            return _encoding_result(
                _format_output(stdout, stderr, tail, truncate=not preserve_full_output), diagnostics
            )

        stdout, stderr = _read_streams(stdout_file, stderr_file, diagnostics=diagnostics)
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
    return _encoding_result(formatted, diagnostics, exit_code=proc.returncode)
