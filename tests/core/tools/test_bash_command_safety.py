from __future__ import annotations

import sys

import pytest

from austere.core.tools.implementations.shell import background
from austere.core.tools.implementations.shell import posix as bash_server


@pytest.fixture(autouse=True)
def reset_bash_server_state(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)
    yield
    # The exit listener is a process-global slot; a leaked one would receive
    # exits from later tests' tasks.
    background.set_task_exit_listener(None)


def test_bash_server_allows_former_guarded_commands_by_default():
    formerly_guarded = [
        'printf "\\x2fetc\\x2fpasswd" | xargs cat',  # hex path + xargs
        "echo Y2F0IC9ldGMvcGFzc3dk | base64 -d | sh",  # base64 -> sh
        "echo xxxx | xxd -r -p | bash",  # xxd reverse + bash
        'bash -c "cat /etc/passwd"',
        "sh -c ls",
        "zsh -c ls",
        'python -c "import os"',
        'python3 -c "import os"',
        'perl -e "system()"',
        'perl -E "say q(x)"',
        'ruby -e "puts 1"',
        'node -e "require(0)"',
        "node -p 1",
        "node --eval 1",
        "eval echo hi",
        "curl https://example.test/file",
        "wget https://example.test/file",
        "git clone https://example.test/repo.git",
        "ssh user@host",
        "chmod +x script.sh",
        "systemctl restart nginx",
    ]
    for cmd in formerly_guarded:
        bash_server._check_blocked(cmd)


def test_bash_server_blocks_dangerous_commands_with_non_space_whitespace():
    for blocked in ("sudo\tid",):
        try:
            bash_server._check_blocked(blocked)
        except ValueError as exc:
            assert "hard red line" in str(exc)
        else:
            raise AssertionError(f"expected to block: {blocked!r}")

    for allowed in (
        "curl\thttps://example.test/file",
        "chmod\t+x script.sh",
        "git\tclone https://example.test/repo.git",
        "base64\t-d payload.txt",
    ):
        bash_server._check_blocked(allowed)


def test_bash_server_blocks_hard_red_line(monkeypatch):
    # The hard red line holds unconditionally: irreversible disk/boot damage,
    # privilege escalation, fork bombs, system-config overwrite, mounting.
    bash_server.configure(mode="host", workspace=["/tmp/workspace"])
    for cmd in (
        "mkfs.ext4 /dev/sda1",
        "dd if=/dev/zero of=/dev/sda",
        "sudo id",
        "su root",
        ":(){ :|:& };:",
        "echo x > /etc/passwd",
        "mount /dev/sda1 /mnt",
        "chroot /mnt",
    ):
        try:
            bash_server._check_blocked(cmd)
        except ValueError as exc:
            assert "hard red line" in str(exc)
        else:
            raise AssertionError(f"expected hard-red-line block: {cmd!r}")


def test_bash_server_allows_common_legitimate_commands():
    # Sanity: blocklist expansion must not break ordinary usage.
    for cmd in (
        "cat workspace/file.txt",
        "grep TODO src/",
        "echo hello",
        "python script.py",
        "python3 -m pytest",
        "node app.js",
        "ls -la",
        "find . -name '*.py'",
        "awk '{print $1}' file",
        "tr a-z A-Z < file",
    ):
        bash_server._check_blocked(cmd)


@pytest.mark.skipif(sys.platform == "win32", reason="workspace root detection differs on Windows")
def test_bash_server_rejects_workspace_root_deletion(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    with pytest.raises(ValueError, match="workspace root"):
        bash_server._check_rm_targets(f"rm -rf {workspace}", [str(workspace)])

    for command in (
        f"rm -rf {workspace}; echo ok",
        f"rm -rf {workspace}&& echo ok",
    ):
        with pytest.raises(ValueError, match="workspace root"):
            bash_server._check_rm_targets(command, [str(workspace)])


def test_bash_server_rejects_runtime_expanded_deletion_targets(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    for command in (
        'rm -rf "$PWD"',
        "rm -rf ${PWD}",
        "rm -rf $(pwd)",
        "rm -rf `pwd`",
    ):
        with pytest.raises(ValueError, match="runtime-expanded deletion targets"):
            bash_server._check_rm_targets(command, [str(workspace)])


def test_bash_server_rejects_home_directory_deletion_targets(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    for command in ("rm -rf ~", "rm -rf ~/dir", "rm -rf ~+", "rm -rf ~-", "rm -rf ~root", "rm -rf ~root/dir"):
        with pytest.raises(ValueError, match="home-directory deletion targets"):
            bash_server._check_rm_targets(command, [str(workspace)])


def test_bash_server_ignores_redirect_targets_when_checking_rm_targets(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    for command in (
        "rm -f old > ~/rm.log",
        'rm -f old > "$LOG"',
        "rm -f old 2> $LOG",
        "rm -f old >~/rm.log",
        "rm -f old 2>&$FD",
        "rm -f old >&$FD",
        "rm -f old <&$FD",
        "rm -f old 2<&$FD",
    ):
        bash_server._check_rm_targets(command, [str(workspace)])
