from __future__ import annotations

import subprocess
import sys

import pytest

from austere.core.mcp.servers import bash_server


def test_bash_server_marks_common_secret_env_names_sensitive():
    assert bash_server._is_sensitive("OPENAI_API_KEY") is True
    assert bash_server._is_sensitive("DEEPSEEK_API_KEY") is True
    assert bash_server._is_sensitive("OPENROUTER_API_KEY") is True
    assert bash_server._is_sensitive("TAVILY_API_KEY") is True
    assert bash_server._is_sensitive("API_KEY") is True
    assert bash_server._is_sensitive("TOKEN") is True
    assert bash_server._is_sensitive("PASSWORD") is True
    assert bash_server._is_sensitive("SECRET") is True
    assert bash_server._is_sensitive("FOO_TOKEN") is True
    assert bash_server._is_sensitive("MY_DSN") is True
    assert bash_server._is_sensitive("PATH") is False
    assert bash_server._is_sensitive("HOME") is False


def test_bash_server_default_env_filters_sensitive_values(monkeypatch, tmp_path):
    monkeypatch.setattr(bash_server, "_minimal_env", False)
    monkeypatch.setenv("OPENAI_API_KEY", "secret")
    monkeypatch.setenv("API_KEY", "secret")
    monkeypatch.setenv("TOKEN", "secret")
    monkeypatch.setenv("PASSWORD", "secret")
    monkeypatch.setenv("SECRET", "secret")
    monkeypatch.setenv("FOO_TOKEN", "secret")
    monkeypatch.setenv("SAFE_VALUE", "ok")

    env = bash_server._build_env(str(tmp_path), sandbox=False)

    assert "OPENAI_API_KEY" not in env
    assert "API_KEY" not in env
    assert "TOKEN" not in env
    assert "PASSWORD" not in env
    assert "SECRET" not in env
    assert "FOO_TOKEN" not in env
    assert env["SAFE_VALUE"] == "ok"


def test_bash_server_host_env_preserves_user_config_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(bash_server, "_minimal_env", False)
    monkeypatch.setenv("HOME", "/Users/real-user")
    monkeypatch.setenv("TMPDIR", "/var/folders/system-temp")
    monkeypatch.setenv("XDG_CACHE_HOME", "/Users/real-user/.cache")
    monkeypatch.setenv("XDG_CONFIG_HOME", "/Users/real-user/.config")
    monkeypatch.setenv("XDG_DATA_HOME", "/Users/real-user/.local/share")
    workspace = tmp_path / "workspace"
    runtime_dir = tmp_path / "runtime"
    workspace.mkdir()

    env = bash_server._build_env(str(workspace), sandbox=False, runtime_dir=str(runtime_dir))

    assert env["PWD"] == str(workspace)
    assert env["HOME"] == "/Users/real-user"
    assert env["TMPDIR"] == str(runtime_dir / "tmp")
    assert env["TMP"] == str(runtime_dir / "tmp")
    assert env["TEMP"] == str(runtime_dir / "tmp")
    assert env["XDG_CACHE_HOME"] == "/Users/real-user/.cache"
    assert env["XDG_CONFIG_HOME"] == "/Users/real-user/.config"
    assert env["XDG_DATA_HOME"] == "/Users/real-user/.local/share"
    assert env["TIKTOKEN_CACHE_DIR"] == str(runtime_dir / "cache" / "tiktoken")
    assert env["DATA_GYM_CACHE_DIR"] == str(runtime_dir / "cache" / "tiktoken")
    assert env["HOME"] != str(workspace)
    assert env["TMPDIR"] != str(workspace)
    assert not (runtime_dir / "home").exists()
    assert (runtime_dir / "tmp").is_dir()


def test_bash_server_sandbox_env_uses_isolated_user_config_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(bash_server, "_minimal_env", False)
    monkeypatch.setenv("HOME", "/Users/real-user")
    runtime_dir = tmp_path / "runtime"

    env = bash_server._build_env(str(runtime_dir), sandbox=True, runtime_dir=str(runtime_dir))

    assert env["HOME"] == str(runtime_dir / "home")
    assert env["XDG_CACHE_HOME"] == str(runtime_dir / "cache")
    assert env["XDG_CONFIG_HOME"] == str(runtime_dir / "config")
    assert env["XDG_DATA_HOME"] == str(runtime_dir / "data")
    assert env["TMPDIR"] == str(runtime_dir / "tmp")
    assert (runtime_dir / "home").is_dir()
    assert (runtime_dir / "config").is_dir()
    assert (runtime_dir / "data").is_dir()


def test_bash_server_rejects_shell_variable_paths_in_host_mode():
    roots = ["/tmp/workspace"]

    for command in (
        "cat $HOME/.ssh/authorized_keys",
        "cat ${HOME}/.ssh/authorized_keys",
        "cat $PWD/file.txt",
        "cat $(pwd)/file.txt",
    ):
        try:
            bash_server._check_paths(command, roots)
        except ValueError as exc:
            assert "shell expansion is not allowed" in str(exc)
        else:
            raise AssertionError(f"command was not rejected: {command}")


def test_bash_server_trust_allows_shell_expansion_but_keeps_literal_guard(monkeypatch, tmp_path):
    # host + --trust concedes the path guardrail is best-effort, so shell
    # expansion / command substitution is allowed (consistent with allowing
    # python -c). Literal ($-free) out-of-workspace paths are still rejected.
    roots = [str(tmp_path)]
    monkeypatch.setattr(bash_server, "_trust", True)

    for command in (
        "wc -l $(find austere -name '*.py' | sort)",
        "echo $HOME",
        'echo "total: $count"',
        "cat $HOME/.ssh/id_rsa",
    ):
        bash_server._check_paths(command, roots)

    # A literal path outside the workspace stays blocked even under trust.
    with pytest.raises(ValueError, match="outside allowed workspace"):
        bash_server._check_paths("cat /etc/passwd", roots)

    # Sandbox mode (roots=None) stays strict regardless of trust.
    with pytest.raises(ValueError, match="shell expansion is not allowed"):
        bash_server._check_paths("echo $HOME", None)


def test_bash_server_allows_http_urls_in_path_guard(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    roots = [str(workspace)]

    bash_server._check_paths('curl -s -o /dev/null -w "%{http_code}" http://localhost:3099/', roots)
    bash_server._check_paths("curl https://example.test/path/with/slashes?next=/status", roots)


def test_bash_server_allows_safe_redirect_target_before_command_separator(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    bash_server._check_paths("fuser -k 3099/tcp 2>/dev/null; sleep 1", [str(workspace)])


def test_bash_server_rejects_file_urls_outside_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    with pytest.raises(ValueError, match="outside allowed workspace"):
        bash_server._check_paths("curl file:///etc/passwd", [str(workspace)])


def test_bash_server_rejects_absolute_paths_inside_options(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "script.py").write_text("", encoding="utf-8")
    (workspace / "needle").write_text("", encoding="utf-8")
    (workspace / "file").write_text("", encoding="utf-8")

    for command in (
        "python script.py --config=/etc/passwd",
        "grep --exclude=/etc/passwd needle file",
        "echo --target=/etc/passwd",
    ):
        with pytest.raises(ValueError, match="outside allowed workspace"):
            bash_server._check_paths(command, [str(workspace)])


def test_bash_server_rejects_absolute_paths_inside_wrapped_command_strings(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    for command in (
        "env -S 'cat /etc/passwd'",
        "nohup 'cat /etc/passwd'",
    ):
        with pytest.raises(ValueError, match="outside allowed workspace"):
            bash_server._check_paths(command, [str(workspace)])


def test_bash_server_rejects_symlinked_relative_path_outside_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    outside_file = outside / "secret.txt"
    outside_file.write_text("secret", encoding="utf-8")
    link = workspace / "leak"
    try:
        link.symlink_to(outside_file)
    except OSError:
        pytest.skip("symlink creation unavailable on this platform")

    with pytest.raises(ValueError, match="outside allowed workspace"):
        bash_server._check_paths("cat leak", [str(workspace)])


def test_bash_server_rejects_symlinked_relative_executable_as_file_argument(tmp_path):
    workspace = tmp_path / "workspace"
    bin_dir = workspace / ".venv" / "bin"
    bin_dir.mkdir(parents=True)
    python_link = bin_dir / "python"
    try:
        python_link.symlink_to(sys.executable)
    except OSError:
        pytest.skip("symlink creation unavailable on this platform")

    with pytest.raises(ValueError, match="outside allowed workspace"):
        bash_server._check_paths("cat .venv/bin/python", [str(workspace)])


def test_bash_server_rejects_new_file_under_symlinked_relative_directory(tmp_path):
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    link = workspace / "leak_dir"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation unavailable on this platform")

    with pytest.raises(ValueError, match="outside allowed workspace"):
        bash_server._check_paths("echo hi > leak_dir/new.txt", [str(workspace)])


def test_bash_server_rejects_attached_redirect_under_symlinked_relative_directory(tmp_path):
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    link = workspace / "leak_dir"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation unavailable on this platform")

    with pytest.raises(ValueError, match="outside allowed workspace"):
        bash_server._check_paths("echo hi>leak_dir/new.txt", [str(workspace)])


def test_bash_server_does_not_treat_quoted_comparison_as_redirect(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    bash_server._check_paths('echo "literal > /etc/passwd"', [str(workspace)])


def test_bash_server_rejects_glob_under_symlinked_relative_directory(tmp_path):
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    link = workspace / "leak_dir"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation unavailable on this platform")

    with pytest.raises(ValueError, match="outside allowed workspace"):
        bash_server._check_paths("cat leak_dir/*.txt", [str(workspace)])


def test_bash_server_allows_relative_path_inside_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "notes.txt").write_text("ok", encoding="utf-8")

    bash_server._check_paths("cat notes.txt", [str(workspace)])


def test_bash_server_allows_host_absolute_executable_in_command_position(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "script.py").write_text("print('ok')\n", encoding="utf-8")

    bash_server._check_paths(f"{sys.executable} script.py", [str(workspace)])


def test_bash_server_allows_symlinked_relative_executable_in_command_position(tmp_path):
    workspace = tmp_path / "workspace"
    bin_dir = workspace / ".venv" / "bin"
    bin_dir.mkdir(parents=True)
    (workspace / "server.py").write_text("print('ok')\n", encoding="utf-8")
    python_link = bin_dir / "python"
    try:
        python_link.symlink_to(sys.executable)
    except OSError:
        pytest.skip("symlink creation unavailable on this platform")

    bash_server._check_paths(".venv/bin/python server.py", [str(workspace)])


def test_bash_server_allows_symlinked_relative_executable_after_nohup(tmp_path):
    workspace = tmp_path / "workspace"
    bin_dir = workspace / ".venv" / "bin"
    bin_dir.mkdir(parents=True)
    (workspace / "server.py").write_text("print('ok')\n", encoding="utf-8")
    python_link = bin_dir / "python"
    try:
        python_link.symlink_to(sys.executable)
    except OSError:
        pytest.skip("symlink creation unavailable on this platform")

    bash_server._check_paths(
        f'cd {workspace} && nohup .venv/bin/python server.py > server.log 2>&1 & echo "PID: $!"',
        [str(workspace)],
    )


def test_bash_server_checks_redirect_targets(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    bash_server._check_paths("echo hi > server.log 2>&1", [str(workspace)])
    bash_server._check_paths("echo hi 2>server.err", [str(workspace)])

    with pytest.raises(ValueError, match="outside allowed workspace"):
        bash_server._check_paths("echo hi > /etc/passwd", [str(workspace)])


def test_bash_server_allows_shell_status_parameters_in_arguments(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    for command in ('echo "PID: $!"', "echo $?", "echo $$", "echo $#"):
        bash_server._check_paths(command, [str(workspace)])


def test_bash_server_blocks_indirect_execution_and_decode_channels():
    # Static path/blocklist analysis cannot see through indirect-execution
    # channels (xargs, base64 -d, bash -c, python -c, …). Block the channels
    # themselves. Verified PoCs that previously slipped through:
    blocked_vectors = [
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
    ]
    for cmd in blocked_vectors:
        try:
            bash_server._check_blocked(cmd)
        except ValueError as exc:
            assert "command blocked for safety" in str(exc)
        else:
            raise AssertionError(f"expected to block: {cmd}")


def test_bash_server_blocks_dangerous_commands_with_non_space_whitespace():
    # Mixes guarded (curl/chmod/git clone/base64) and hard-red-line (sudo)
    # patterns; both raise, with different prefixes.
    for cmd in (
        "curl\thttps://example.test/file",
        "sudo\tid",
        "chmod\t+x script.sh",
        "git\tclone https://example.test/repo.git",
        "base64\t-d payload.txt",
    ):
        try:
            bash_server._check_blocked(cmd)
        except ValueError as exc:
            assert "command blocked" in str(exc)
        else:
            raise AssertionError(f"expected to block: {cmd!r}")


def test_bash_server_trust_mode_relaxes_guarded_commands(monkeypatch):
    # --trust drops the guarded list (networking, downloads, inline scripts,
    # permission tweaks). Safety then relies on per-command approval + isolation.
    monkeypatch.setattr(bash_server, "_trust", True)
    for cmd in (
        "curl https://example.test/file",
        "wget https://example.test/file",
        "git clone https://example.test/repo.git",
        "ssh user@host",
        'python -c "import os"',
        "echo Y2F0 | base64 -d | sh",
        "chmod +x script.sh",
        "systemctl restart nginx",
    ):
        bash_server._check_blocked(cmd)


def test_bash_server_trust_mode_still_blocks_hard_red_line(monkeypatch):
    # The hard red line holds even under --trust: irreversible disk/boot damage,
    # privilege escalation, fork bombs, system-config overwrite, mounting.
    monkeypatch.setattr(bash_server, "_trust", True)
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


def test_bash_server_sandbox_mode_requires_unshare(monkeypatch, capsys):
    monkeypatch.setattr(bash_server, "_UNSHARE_AVAILABLE", False)
    monkeypatch.setattr("sys.argv", ["bash_server", "--mode", "sandbox"])

    with pytest.raises(SystemExit) as excinfo:
        bash_server.main()

    assert excinfo.value.code == 1
    err = capsys.readouterr().err
    assert "unshare" in err
    assert "sandbox" in err


def test_bash_server_closes_child_stdin(monkeypatch, tmp_path):
    captured = {}

    class FakeProc:
        pid = 123
        returncode = 0

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(bash_server, "_mode", "host")
    monkeypatch.setattr(bash_server, "_workspace", [str(tmp_path)])
    monkeypatch.setattr(bash_server, "_check_blocked", lambda command: None)
    monkeypatch.setattr(bash_server, "_check_paths", lambda command, roots: None)
    monkeypatch.setattr(bash_server, "_check_rm_targets", lambda command, roots: None)

    def fake_popen(*args, **kwargs):
        captured.update(kwargs)
        return FakeProc()

    monkeypatch.setattr(bash_server.subprocess, "Popen", fake_popen)

    result = bash_server.bash("echo ok", "smoke test")

    assert "[exit code: 0]" in result
    assert captured["stdin"] is subprocess.DEVNULL


def test_bash_server_host_runtime_dir_is_cleaned(monkeypatch, tmp_path):
    captured = {}
    workspace = tmp_path / "workspace"
    runtime_dir = tmp_path / "runtime"
    workspace.mkdir()

    class FakeProc:
        pid = 123
        returncode = 0

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(bash_server, "_mode", "host")
    monkeypatch.setattr(bash_server, "_workspace", [str(workspace)])
    monkeypatch.setattr(bash_server, "_check_blocked", lambda command: None)
    monkeypatch.setattr(bash_server, "_check_paths", lambda command, roots: None)
    monkeypatch.setattr(bash_server, "_check_rm_targets", lambda command, roots: None)
    monkeypatch.setattr(bash_server.tempfile, "mkdtemp", lambda prefix: str(runtime_dir))

    def fake_popen(*args, **kwargs):
        captured.update(kwargs)
        return FakeProc()

    monkeypatch.setattr(bash_server.subprocess, "Popen", fake_popen)

    result = bash_server.bash("echo ok", "smoke test")

    assert "[exit code: 0]" in result
    assert captured["cwd"] == str(workspace)
    assert captured["env"]["TMPDIR"] == str(runtime_dir / "tmp")
    assert captured["env"]["HOME"] != str(runtime_dir / "home")
    assert not runtime_dir.exists()


def test_bash_server_timeout_does_not_wait_forever_when_termination_fails(monkeypatch, tmp_path):
    class FakeProc:
        pid = 123
        returncode = None

        def poll(self):
            return None

        def kill(self):
            return None

        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired(["bash"], timeout)

    monkeypatch.setattr(bash_server, "_mode", "host")
    monkeypatch.setattr(bash_server, "_workspace", [str(tmp_path)])
    monkeypatch.setattr(bash_server, "_check_blocked", lambda command: None)
    monkeypatch.setattr(bash_server, "_check_paths", lambda command, roots: None)
    monkeypatch.setattr(bash_server, "_check_rm_targets", lambda command, roots: None)
    monkeypatch.setattr(bash_server.subprocess, "Popen", lambda *args, **kwargs: FakeProc())

    result = bash_server.bash("long running", "verify timeout handling", timeout=1)

    assert result == "Error: command timed out after 1s and could not be terminated"


def test_bash_server_background_command_returns_without_waiting_for_child(monkeypatch, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    monkeypatch.setattr(bash_server, "_mode", "host")
    monkeypatch.setattr(bash_server, "_workspace", [str(workspace)])
    monkeypatch.setattr(bash_server, "_check_blocked", lambda command: None)
    monkeypatch.setattr(bash_server, "_check_paths", lambda command, roots: None)
    monkeypatch.setattr(bash_server, "_check_rm_targets", lambda command, roots: None)

    result = bash_server.bash(
        "sleep 5 & echo started",
        "verify background process does not hold output capture open",
        timeout=1,
    )

    assert "started" in result
    assert "[exit code: 0]" in result


def test_bash_server_rejects_blank_explanation():
    assert bash_server.bash("echo ok", "") == "Error: explanation is required and must be non-empty"
    assert bash_server.bash("echo ok", "   ") == "Error: explanation is required and must be non-empty"
