from __future__ import annotations

import sys

import pytest

from austere.core.tools.contracts.result import ToolResult as _ToolResult  # noqa: E402
from austere.core.tools.implementations.shell import background
from austere.core.tools.implementations.shell import posix as bash_server
from austere.core.tools.implementations.shell.runner import (  # noqa: E402
    SANDBOX_DENIAL_DATA_KEY,
    SANDBOX_DENIAL_HINT,
    detect_sandbox_denial,
)


@pytest.fixture(autouse=True)
def reset_bash_server_state(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)
    yield
    # The exit listener is a process-global slot; a leaked one would receive
    # exits from later tests' tasks.
    background.set_task_exit_listener(None)


class _PassthroughBackend:
    """Fake backend whose wrap is the identity: commands run unwrapped but the
    facade believes they are sandboxed (spec is non-None)."""

    name = "passthrough"
    protects_git_symlink = True

    def available(self) -> bool:
        return True

    def wrap_command(self, command, spec):
        return command

    def preexec(self, spec):
        return None


@pytest.mark.parametrize(
    "stderr",
    [
        "bash: /Users/u/.npm/x: Permission denied",
        "npm error code EACCES",
        "touch: cannot touch 'f': Read-only file system",
        "mkdir: /opt/x: Operation not permitted",
        "rename failed: EPERM",
        "write error: EROFS",
        # Writability-probing tools report the denial in their own words,
        # without an errno spelling: create-next-app's actual messages, plus
        # generalized variants — the probe phrasings must keep matching any
        # tool that pairs them with a filesystem noun, not one tool's exact
        # sentence.
        "The application path is not writable, please check folder permissions and try again.",
        "It is likely you do not have write permissions for this folder.",
        "Error: target directory is not writable",
        "no write permission for the destination folder",
    ],
)
def test_detect_sandbox_denial_matches_denial_signatures(stderr):
    assert detect_sandbox_denial("", stderr, 1) is True


def test_detect_sandbox_denial_requires_nonzero_exit():
    assert detect_sandbox_denial("", "Permission denied", 0) is False
    assert detect_sandbox_denial("", "Permission denied", None) is False


def test_detect_sandbox_denial_ignores_unrelated_failures():
    assert detect_sandbox_denial("", "SyntaxError: invalid syntax", 1) is False
    # Word-boundary errno codes: substrings inside longer identifiers no match.
    assert detect_sandbox_denial("", "MY_EACCESS_FLAG unset", 2) is False
    # Bare write-failure phrasings are application errors, not denials — a
    # real denied write prints strerror next to them (matched separately).
    assert detect_sandbox_denial("", "PIL.UnidentifiedImageError: cannot write mode RGBA as JPEG", 1) is False
    assert detect_sandbox_denial("", "database error: unable to write due to disk full", 1) is False
    # Probe phrasings on NON-filesystem objects (streams, remote bucket or
    # repository ACLs) are not sandbox denials — the filesystem-noun anchor
    # must keep these out.
    assert detect_sandbox_denial("", "TypeError: stream is not writable", 1) is False
    assert detect_sandbox_denial("", "AccessDenied: missing write permission for remote bucket", 1) is False
    assert detect_sandbox_denial("", "API error: insufficient write permissions for repository", 1) is False


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash test")
def test_bash_sandboxed_denial_returns_marked_tool_result(monkeypatch, tmp_path):
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", _PassthroughBackend())
    bash_server.configure(mode="sandbox", workspace=[str(tmp_path)])

    result = bash_server.bash("echo 'Permission denied' >&2; exit 1", "sandbox denial detection test")

    assert isinstance(result, _ToolResult)
    assert result.data == {SANDBOX_DENIAL_DATA_KEY: True}
    assert result.exit_code == 1
    assert result.text.endswith(SANDBOX_DENIAL_HINT)
    assert "[exit code: 1]" in result.text


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash test")
def test_bash_sandboxed_denial_hint_survives_truncation(monkeypatch, tmp_path):
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", _PassthroughBackend())
    bash_server.configure(mode="sandbox", workspace=[str(tmp_path)])

    result = bash_server.bash(
        "python3 -c \"print('x' * 60000)\"; echo 'Permission denied' >&2; exit 1",
        "sandbox denial truncation test",
        timeout=30,
    )

    assert isinstance(result, _ToolResult)
    marker_index = result.text.find("[truncated to")
    assert marker_index != -1
    assert result.text.index(SANDBOX_DENIAL_HINT) > marker_index


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash test")
def test_bash_sandboxed_success_and_clean_failures_return_plain_string(monkeypatch, tmp_path):
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", _PassthroughBackend())
    bash_server.configure(mode="sandbox", workspace=[str(tmp_path)])

    assert isinstance(bash_server.bash("echo ok", "sandbox success test"), str)
    assert isinstance(bash_server.bash("echo boom >&2; exit 1", "sandbox plain failure test"), str)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash test")
def test_bash_host_and_escape_runs_never_carry_denial_marker(monkeypatch, tmp_path):
    # Host mode: no sandbox, no marker even on matching output.
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    result = bash_server.bash("echo 'Permission denied' >&2; exit 1", "host failure test")
    assert isinstance(result, str)
    assert SANDBOX_DENIAL_HINT not in result

    # sandbox=false escape inside sandbox mode: this specific run is unconfined.
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", _PassthroughBackend())
    bash_server.configure(mode="sandbox", workspace=[str(tmp_path)])
    result = bash_server.bash("echo 'Permission denied' >&2; exit 1", "escape failure test", sandbox=False)
    assert isinstance(result, str)
    assert SANDBOX_DENIAL_HINT not in result
