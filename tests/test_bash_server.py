from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import time

import pytest

from austere.core.tools.flow.execution_context import (
    ToolExecutionContext,
    emit_tool_output_delta,
    reset_tool_execution_context,
    set_tool_execution_context,
)
from austere.core.tools.implementations.shell import posix as bash_server


@pytest.fixture(autouse=True)
def reset_bash_server_state(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)


@pytest.mark.parametrize("sandbox", [None, 0, 1, "", [], {}])
def test_bash_server_rejects_non_boolean_sandbox(sandbox):
    result = bash_server.bash("echo hi", "test invalid sandbox argument", sandbox=sandbox)

    assert result == "Error: sandbox must be a boolean"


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


def test_bash_server_host_env_inherits_full_user_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAI_API_KEY", "secret")
    monkeypatch.setenv("DATABASE_URL", "postgres://localhost/dev")
    monkeypatch.setenv("FOO_TOKEN", "dev-token")
    monkeypatch.setenv("SAFE_VALUE", "ok")

    env = bash_server._build_env(str(tmp_path), sandbox=False)

    assert env["OPENAI_API_KEY"] == "secret"
    assert env["DATABASE_URL"] == "postgres://localhost/dev"
    assert env["FOO_TOKEN"] == "dev-token"
    assert env["SAFE_VALUE"] == "ok"


def test_bash_server_sandbox_env_filters_sensitive_values(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAI_API_KEY", "secret")
    monkeypatch.setenv("API_KEY", "secret")
    monkeypatch.setenv("TOKEN", "secret")
    monkeypatch.setenv("PASSWORD", "secret")
    monkeypatch.setenv("SECRET", "secret")
    monkeypatch.setenv("FOO_TOKEN", "secret")
    monkeypatch.setenv("SAFE_VALUE", "ok")
    runtime_dir = tmp_path / "runtime"

    env = bash_server._build_env(str(runtime_dir), sandbox=True, runtime_dir=str(runtime_dir))

    assert "OPENAI_API_KEY" not in env
    assert "API_KEY" not in env
    assert "TOKEN" not in env
    assert "PASSWORD" not in env
    assert "SECRET" not in env
    assert "FOO_TOKEN" not in env
    assert env["SAFE_VALUE"] == "ok"


def test_bash_server_host_env_preserves_user_config_paths(monkeypatch, tmp_path):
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


def test_bash_server_sandbox_env_reads_real_config_writes_cache_to_runtime(monkeypatch, tmp_path):
    # Read-real, write-sandbox: HOME and the config/data XDG dirs stay at the
    # real home so tools read the user's real config/identity, while only the
    # write-hot cache + tmp are redirected into the writable runtime dir. The
    # sandbox still denies writes under the real home (enforced by the OS layer).
    monkeypatch.setenv("HOME", "/Users/real-user")
    monkeypatch.setenv("XDG_CONFIG_HOME", "/Users/real-user/.config")
    monkeypatch.setenv("XDG_DATA_HOME", "/Users/real-user/.local/share")
    runtime_dir = tmp_path / "runtime"

    env = bash_server._build_env(str(runtime_dir), sandbox=True, runtime_dir=str(runtime_dir))

    # Real home + config/data reads.
    assert env["HOME"] == "/Users/real-user"
    assert env["XDG_CONFIG_HOME"] == "/Users/real-user/.config"
    assert env["XDG_DATA_HOME"] == "/Users/real-user/.local/share"
    # Write-hot caches redirected into the writable runtime dir.
    assert env["XDG_CACHE_HOME"] == str(runtime_dir / "cache")
    assert env["TMPDIR"] == str(runtime_dir / "tmp")
    # No throwaway home/config/data dirs are created any more.
    assert not (runtime_dir / "home").exists()
    assert not (runtime_dir / "config").exists()
    assert not (runtime_dir / "data").exists()


def test_bash_server_sandbox_env_redirects_npm_and_yarn_cache(monkeypatch, tmp_path):
    # npm/yarn ignore XDG and hardcode caches under HOME, which the sandbox
    # denies; their pure-cache dirs are redirected into the runtime cache dir.
    monkeypatch.setenv("HOME", "/Users/real-user")
    monkeypatch.delenv("npm_config_cache", raising=False)
    monkeypatch.delenv("YARN_CACHE_FOLDER", raising=False)
    runtime_dir = tmp_path / "runtime"

    env = bash_server._build_env(str(runtime_dir), sandbox=True, runtime_dir=str(runtime_dir))

    assert env["npm_config_cache"] == str(runtime_dir / "cache" / "npm")
    assert env["YARN_CACHE_FOLDER"] == str(runtime_dir / "cache" / "yarn")


def test_bash_server_host_env_does_not_redirect_npm_and_yarn_cache(monkeypatch, tmp_path):
    monkeypatch.delenv("npm_config_cache", raising=False)
    monkeypatch.delenv("YARN_CACHE_FOLDER", raising=False)
    runtime_dir = tmp_path / "runtime"

    env = bash_server._build_env(str(runtime_dir), sandbox=False, runtime_dir=str(runtime_dir))

    assert "npm_config_cache" not in env
    assert "YARN_CACHE_FOLDER" not in env


def test_bash_server_format_output_caps_long_output():
    stdout = "x" * 60_000

    output = bash_server._format_output(stdout, "warning", "[exit code: 0]")

    assert len(output) < len(stdout)
    assert output.startswith("x" * bash_server._MAX_OUTPUT_CHARS)
    assert output.endswith(f"[truncated to {bash_server._MAX_OUTPUT_CHARS} chars]")


@pytest.mark.skipif(sys.platform == "win32", reason="preexec_fn not supported on Windows")
def test_bash_server_streams_foreground_output_delta():
    events = []
    token = set_tool_execution_context(
        ToolExecutionContext(
            run_id="run_stream",
            step_id="step_1",
            node_id="tools",
            invocation_id="invocation_1",
            checkpoint_id="",
            stream_sink=events.append,
        )
    )
    try:
        script = "import time; print('one', flush=True); time.sleep(0.1); print('two', flush=True)"
        output = bash_server.bash(
            f"{shlex.quote(sys.executable)} -c {shlex.quote(script)}",
            explanation="test streaming output",
            timeout=5,
        )
    finally:
        reset_tool_execution_context(token)

    assert "one" in output
    assert "two" in output
    assert "[exit code: 0]" in output
    assert any(event["stream"] == "stdout" and "one" in event["text"] for event in events)


def test_emit_tool_output_delta_ignores_stream_sink_failure():
    token = set_tool_execution_context(
        ToolExecutionContext(
            run_id="run_stream",
            step_id="step_1",
            node_id="tools",
            invocation_id="invocation_1",
            checkpoint_id="",
            stream_sink=lambda _event: (_ for _ in ()).throw(RuntimeError("callback failure")),
        )
    )
    try:
        emit_tool_output_delta("stdout", "one\n")
    finally:
        reset_tool_execution_context(token)


@pytest.mark.skipif(sys.platform == "win32", reason="preexec_fn not supported on Windows")
def test_bash_server_ignores_stream_sink_failure():
    token = set_tool_execution_context(
        ToolExecutionContext(
            run_id="run_stream",
            step_id="step_1",
            node_id="tools",
            invocation_id="invocation_1",
            checkpoint_id="",
            stream_sink=lambda _event: (_ for _ in ()).throw(RuntimeError("callback failure")),
        )
    )
    try:
        script = "print('one', flush=True)"
        output = bash_server.bash(
            f"{shlex.quote(sys.executable)} -c {shlex.quote(script)}",
            explanation="test streaming output",
            timeout=5,
        )
    finally:
        reset_tool_execution_context(token)

    assert "one" in output
    assert "[exit code: 0]" in output
    assert "callback failure" not in output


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


def test_bash_server_allows_echo_text_that_looks_like_absolute_path(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    bash_server._check_paths('echo "// Header-only implementation" > stub.cpp', [str(workspace)])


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


def test_bash_toolset_sandbox_mode_requires_backend(monkeypatch, tmp_path):
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", None)

    with pytest.raises(RuntimeError) as excinfo:
        bash_server.configure(mode="sandbox", workspace=[str(tmp_path)])

    assert "sandbox" in str(excinfo.value)
    assert "backend" in str(excinfo.value)


def test_bash_toolset_sandbox_mode_requires_workspace():
    with pytest.raises(ValueError) as excinfo:
        bash_server.configure(mode="sandbox")

    assert "workspace" in str(excinfo.value)


def test_bash_server_closes_child_stdin(monkeypatch, tmp_path):
    captured = {}

    class FakeProc:
        pid = 123
        returncode = 0

        def wait(self, timeout=None):
            return 0

    bash_server.configure(mode="host", workspace=[str(tmp_path)])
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


def test_bash_server_execution_does_not_run_workspace_path_guard(monkeypatch, tmp_path):
    class FakeProc:
        pid = 123
        returncode = 0

        def wait(self, timeout=None):
            return 0

    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    monkeypatch.setattr(
        bash_server,
        "_check_paths",
        lambda command, roots: (_ for _ in ()).throw(AssertionError("_check_paths should not be called")),
    )
    monkeypatch.setattr(bash_server, "_check_rm_targets", lambda command, roots: None)
    monkeypatch.setattr(bash_server.subprocess, "Popen", lambda *args, **kwargs: FakeProc())

    result = bash_server.bash("cat /etc/passwd", "verify path guard is not used")

    assert "[exit code: 0]" in result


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

    bash_server.configure(mode="host", workspace=[str(workspace)])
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

    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    monkeypatch.setattr(bash_server, "_check_blocked", lambda command: None)
    monkeypatch.setattr(bash_server, "_check_paths", lambda command, roots: None)
    monkeypatch.setattr(bash_server, "_check_rm_targets", lambda command, roots: None)
    monkeypatch.setattr(bash_server.subprocess, "Popen", lambda *args, **kwargs: FakeProc())

    result = bash_server.bash("long running", "verify timeout handling", timeout=1)

    assert result == "[timed out after 1s; process could not be terminated]"


@pytest.mark.skipif(sys.platform == "win32", reason="preexec_fn not supported on Windows")
def test_bash_server_background_command_returns_without_waiting_for_child(monkeypatch, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    bash_server.configure(mode="host", workspace=[str(workspace)])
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


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_bash_run_in_background_lifecycle(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])

    started = bash_server.bash(
        "echo hello-bg; sleep 30",
        "start a long-running background process",
        run_in_background=True,
    )
    assert "started background task" in started
    match = re.search(r"started background task '([0-9a-f]+)'", started)
    assert match is not None
    task_id = match.group(1)

    # Output is captured incrementally; the launch call did not block on sleep.
    output = ""
    for _ in range(50):
        output += bash_server.bash_output(task_id)
        if "hello-bg" in output:
            break
        time.sleep(0.1)
    assert "hello-bg" in output
    assert "running" in bash_server.bash_output(task_id)

    killed = bash_server.bash_kill(task_id)
    assert "killed background task" in killed
    assert "unknown background task" in bash_server.bash_output(task_id)


def test_bash_output_unknown_task_id():
    assert bash_server.bash_output("does-not-exist") == "Error: unknown background task 'does-not-exist'"
    assert bash_server.bash_kill("does-not-exist") == "Error: unknown background task 'does-not-exist'"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_bash_background_forces_unbuffered_python_output(tmp_path):
    # Without PYTHONUNBUFFERED the single print would stay buffered in the
    # child until exit and bash_output would see nothing during the sleep.
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    code = "import time; print('py-line'); time.sleep(30)"
    started = bash_server.bash(
        f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}",
        "verify background python output is unbuffered",
        run_in_background=True,
    )
    match = re.search(r"started background task '([0-9a-f]+)'", started)
    assert match is not None
    task_id = match.group(1)

    try:
        output = ""
        for _ in range(50):
            output += bash_server.bash_output(task_id)
            if "py-line" in output:
                break
            time.sleep(0.1)
        assert "py-line" in output
    finally:
        bash_server.bash_kill(task_id)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_bash_kill_keeps_task_when_termination_unconfirmed(monkeypatch, tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    started = bash_server.bash("sleep 30", "start a background process", run_in_background=True)
    match = re.search(r"started background task '([0-9a-f]+)'", started)
    assert match is not None
    task_id = match.group(1)

    try:
        # Simulate a process that does not die within the grace period.
        monkeypatch.setattr(bash_server, "_terminate_process_group", lambda proc: None)
        monkeypatch.setattr(bash_server, "_wait_after_terminate", lambda proc: False)

        result = bash_server.bash_kill(task_id)
        assert "still terminating" in result
        # The task stays registered so it can be retried, inspected, and reaped.
        assert task_id in bash_server._background_tasks
        assert "unknown background task" not in bash_server.bash_output(task_id)
    finally:
        monkeypatch.undo()
        bash_server.bash_kill(task_id)


def _run_context_token(run_id: str):
    return set_tool_execution_context(
        ToolExecutionContext(
            run_id=run_id,
            step_id="step",
            node_id="tools",
            invocation_id="inv",
            checkpoint_id="",
        )
    )


def _start_background_task_as(run_id: str) -> str:
    token = _run_context_token(run_id)
    try:
        started = bash_server.bash("sleep 30", "start an owned background process", run_in_background=True)
    finally:
        reset_tool_execution_context(token)
    match = re.search(r"started background task '([0-9a-f]+)'", started)
    assert match is not None
    return match.group(1)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_background_task_owned_by_another_run_is_refused(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    task_id = _start_background_task_as("run-a")
    expected_error = f"Error: background task '{task_id}' belongs to another run."

    try:
        token = _run_context_token("run-b")
        try:
            assert bash_server.bash_kill(task_id) == expected_error
            assert bash_server.bash_output(task_id) == expected_error
        finally:
            reset_tool_execution_context(token)
        # No context at all cannot prove ownership either.
        assert bash_server.bash_kill(task_id) == expected_error
        assert bash_server.bash_output(task_id) == expected_error
        assert task_id in bash_server._background_tasks
    finally:
        token = _run_context_token("run-a")
        try:
            result = bash_server.bash_kill(task_id)
        finally:
            reset_tool_execution_context(token)
    assert "killed background task" in result


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_background_task_owner_run_can_read_and_kill(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    task_id = _start_background_task_as("run-a")

    token = _run_context_token("run-a")
    try:
        assert "running" in bash_server.bash_output(task_id)
        assert "killed background task" in bash_server.bash_kill(task_id)
    finally:
        reset_tool_execution_context(token)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_background_task_without_context_stays_unrestricted(tmp_path):
    # Tasks created outside a tool execution context (direct embedding/tests)
    # record no owner and stay reachable from any caller.
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    started = bash_server.bash("sleep 30", "start an unowned background process", run_in_background=True)
    match = re.search(r"started background task '([0-9a-f]+)'", started)
    assert match is not None
    task_id = match.group(1)

    token = _run_context_token("run-b")
    try:
        assert "running" in bash_server.bash_output(task_id)
        assert "killed background task" in bash_server.bash_kill(task_id)
    finally:
        reset_tool_execution_context(token)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash background test")
def test_bash_kill_removes_task_directory(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)])
    started = bash_server.bash("sleep 30", "start a background process", run_in_background=True)
    match = re.search(r"started background task '([0-9a-f]+)'", started)
    assert match is not None
    task_id = match.group(1)

    task_dir = bash_server._background_tasks[task_id].task_dir
    assert os.path.isdir(task_dir)

    result = bash_server.bash_kill(task_id)
    assert "killed background task" in result
    # A confirmed kill reclaims the task dir immediately, not at process exit.
    assert not os.path.exists(task_dir)


def test_bash_server_sandbox_env_disables_optional_git_locks(monkeypatch, tmp_path):
    # Git metadata is read-only in-sandbox; without this, read commands
    # (status/diff) attempt an opportunistic .git/index.lock refresh and warn.
    monkeypatch.delenv("GIT_OPTIONAL_LOCKS", raising=False)
    runtime_dir = tmp_path / "runtime"

    sandbox_env = bash_server._build_env(str(runtime_dir), sandbox=True, runtime_dir=str(runtime_dir))
    host_env = bash_server._build_env(str(runtime_dir), sandbox=False, runtime_dir=str(runtime_dir))

    assert sandbox_env["GIT_OPTIONAL_LOCKS"] == "0"
    # Host mode has a writable .git; git's default locking behavior stays.
    assert "GIT_OPTIONAL_LOCKS" not in host_env


# --- sandbox write-denial detection ------------------------------------------


from austere.core.tools.contracts.result import ToolResult as _ToolResult  # noqa: E402
from austere.core.tools.implementations.shell.runner import (  # noqa: E402
    SANDBOX_DENIAL_DATA_KEY,
    SANDBOX_DENIAL_HINT,
    detect_sandbox_denial,
)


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
    assert isinstance(bash_server.bash("echo 'Permission denied' >&2; exit 1", "host failure test"), str)

    # sandbox=false escape inside sandbox mode: this specific run is unconfined.
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", _PassthroughBackend())
    bash_server.configure(mode="sandbox", workspace=[str(tmp_path)])
    result = bash_server.bash("echo 'Permission denied' >&2; exit 1", "escape failure test", sandbox=False)
    assert isinstance(result, str)
