from __future__ import annotations

import subprocess

import pytest

from austere.core.tools.implementations.shell import windows as shell_server


@pytest.fixture(autouse=True)
def reset_shell_server_state():
    shell_server.configure(mode="host", workspace=[r"C:\work"], minimal_env=False)


def test_shell_server_default_env_preserves_user_config_paths(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAI_API_KEY", "secret")
    monkeypatch.setenv("DATABASE_URL", "postgres://localhost/dev")
    monkeypatch.setenv("FOO_TOKEN", "dev-token")
    monkeypatch.setenv("SAFE_VALUE", "ok")
    monkeypatch.setenv("USERPROFILE", r"C:\Users\real-user")
    monkeypatch.setenv("HOME", r"C:\Users\real-user")
    monkeypatch.setenv("LOCALAPPDATA", r"C:\Users\real-user\AppData\Local")
    monkeypatch.setenv("APPDATA", r"C:\Users\real-user\AppData\Roaming")
    monkeypatch.setenv("XDG_CACHE_HOME", r"C:\Users\real-user\.cache")
    monkeypatch.setenv("XDG_CONFIG_HOME", r"C:\Users\real-user\.config")
    monkeypatch.setenv("XDG_DATA_HOME", r"C:\Users\real-user\.local\share")
    monkeypatch.setenv("TEMP", r"C:\Users\real-user\AppData\Local\Temp")
    monkeypatch.setenv("TMP", r"C:\Users\real-user\AppData\Local\Temp")
    runtime_dir = tmp_path / "runtime"

    env = shell_server._build_env(r"C:\work", runtime_dir=str(runtime_dir))

    assert env["OPENAI_API_KEY"] == "secret"
    assert env["DATABASE_URL"] == "postgres://localhost/dev"
    assert env["FOO_TOKEN"] == "dev-token"
    assert env["SAFE_VALUE"] == "ok"
    assert env["PWD"] == r"C:\work"
    assert env["USERPROFILE"] == r"C:\Users\real-user"
    assert env["HOME"] == r"C:\Users\real-user"
    assert env["TEMP"] == str(runtime_dir / "tmp")
    assert env["TMP"] == str(runtime_dir / "tmp")
    assert env["LOCALAPPDATA"] == r"C:\Users\real-user\AppData\Local"
    assert env["APPDATA"] == r"C:\Users\real-user\AppData\Roaming"
    assert env["XDG_CACHE_HOME"] == r"C:\Users\real-user\.cache"
    assert env["XDG_CONFIG_HOME"] == r"C:\Users\real-user\.config"
    assert env["XDG_DATA_HOME"] == r"C:\Users\real-user\.local\share"
    assert env["TIKTOKEN_CACHE_DIR"] == str(runtime_dir / "cache" / "tiktoken")
    assert env["DATA_GYM_CACHE_DIR"] == str(runtime_dir / "cache" / "tiktoken")
    assert env["TEMP"] != r"C:\Users\real-user\AppData\Local\Temp"
    assert not (runtime_dir / "home").exists()
    assert (runtime_dir / "tmp").is_dir()


def test_shell_server_format_output_caps_long_output():
    stdout = "x" * 60_000

    output = shell_server._format_output(stdout, "warning", "[exit code: 0]")

    assert len(output) < len(stdout)
    assert output.startswith("x" * shell_server._MAX_OUTPUT_CHARS)
    assert output.endswith(f"[truncated to {shell_server._MAX_OUTPUT_CHARS} chars]")


def test_shell_server_allows_former_guarded_commands_by_default():
    formerly_guarded = [
        "powershell -EncodedCommand ZQBjAGgAbwA=",
        "pwsh -Command Get-ChildItem",
        "iex $payload",
        "Invoke-Expression $payload",
        "Invoke-WebRequest https://example.test/file",
        "curl https://example.test/file",
        "curl.exe https://example.test/file",
        r"C:\Windows\System32\curl.exe https://example.test/file",
        "ssh.exe host.example",
        "scp.exe file host:/tmp/file",
        "certutil -urlcache -split -f https://example.test/file out.exe",
        "shutdown /s",
        r"reg.exe add HKCU\Software\Austere /v x /d y",
        "sc.exe stop Spooler",
        r"icacls.exe C:\work /grant Everyone:F",
    ]
    for command in formerly_guarded:
        shell_server._check_blocked(command)


def test_shell_server_allows_former_guarded_commands_with_non_space_whitespace():
    for command in (
        "certutil\t-urlcache -split -f https://example.test/file out.exe",
        "powershell\t-Command Get-ChildItem",
        "pwsh\t-EncodedCommand ZQBjAGgAbwA=",
        "curl\thttps://example.test/file",
    ):
        shell_server._check_blocked(command)


def test_shell_server_allows_common_legitimate_commands():
    for command in (
        "dir",
        "Get-ChildItem .",
        "python -m pytest",
        "node app.js",
        "type notes.txt",
        "findstr TODO src\\*.py",
    ):
        shell_server._check_blocked(command)


def test_shell_server_allows_red_line_names_as_subcommands():
    # Red-line names only block in command position; as subcommand arguments
    # they are benign and must not be blocked (e.g. `ruff format`).
    for command in (
        "ruff format --check src.py",
        "uv run ruff format --diff src.py tests.py",
        "dotnet format",
        "git format-patch -1",
    ):
        shell_server._check_blocked(command)


def test_shell_server_red_line_does_not_see_into_quoted_wrapper_payloads():
    # KNOWN, DELIBERATE GAP: a red-line command hidden inside a quoted payload
    # passed to a wrapper is a single token and is NOT blocked. The blocklist is
    # a best-effort tripwire, not a security boundary (per-command approval is
    # the real control). If a maintainer later tightens this by parsing nested
    # shell strings, update this test consciously rather than assuming the red
    # line already covered these forms. The unquoted forms remain blocked (see
    # test_shell_server_blocks_hard_red_line).
    for command in (
        'cmd /c "format C:"',
        'powershell -Command "format C:"',
    ):
        shell_server._check_blocked(command)  # does not raise


def test_shell_server_blocks_hard_red_line(monkeypatch):
    # The hard red line holds for command-position invocations, including
    # unquoted wrapper forms (`cmd /c format C:`): disk/boot/backup destruction,
    # mounting, and privilege escalation. Quoted wrapper payloads are a known
    # gap, see test_shell_server_red_line_does_not_see_into_quoted_wrapper_payloads.
    shell_server.configure(mode="host", workspace=[r"C:\work"])
    for command in (
        "diskpart /s script.txt",
        "format C: /q",
        "runas /user:Administrator cmd",
        "bcdedit /set nx AlwaysOn",
        "mountvol X: \\\\?\\Volume{guid}\\",
        "wbadmin delete backup",
        "cipher /w:C",
        # .exe / .com / full-path / quoted variants must not dodge the red line
        # (caught via command-name match, not the bare pattern).
        "cipher.exe /w:C",
        r"C:\Windows\System32\cipher.exe /w:C",
        '"cipher.exe" /w:C',
        "format.com C: /q",
        r"C:\Windows\System32\format.com C: /q",
        # Unquoted wrapper forms stay blocked: the wrapped command is command
        # position (only the quoted-payload form is a known gap).
        "cmd /c format C:",
    ):
        try:
            shell_server._check_blocked(command)
        except ValueError as exc:
            assert "hard red line" in str(exc)
        else:
            raise AssertionError(f"expected hard-red-line block: {command!r}")


def test_shell_server_rejects_absolute_paths_outside_workspace():
    try:
        shell_server._check_paths(r"type C:\Windows\win.ini", [r"C:\work"])
    except ValueError as exc:
        assert "outside allowed workspace" in str(exc)
    else:
        raise AssertionError("expected outside absolute path to be rejected")


def test_shell_server_allows_host_absolute_executable_in_command_position():
    shell_server._check_paths(r"C:\Python312\python.exe server.py", [r"C:\work"])


def test_shell_server_allows_absolute_paths_inside_workspace():
    shell_server._check_paths(r"type C:\work\notes.txt", [r"C:\work"])


def test_shell_server_allows_cd_to_workspace_absolute_path():
    shell_server._check_paths(r"cd C:\work", [r"C:\work"])
    shell_server._check_paths(r"cd C:/work", [r"C:\work"])
    shell_server._check_paths(r"cd \\?\C:\work", [r"C:\work"])


def test_shell_server_rejects_extended_absolute_paths_outside_workspace():
    try:
        shell_server._check_paths(r"type \\?\C:\Windows\win.ini", [r"C:\work"])
    except ValueError as exc:
        assert "outside allowed workspace" in str(exc)
    else:
        raise AssertionError("expected outside extended path to be rejected")


def test_shell_server_rejects_drive_relative_paths():
    try:
        shell_server._check_paths(r"type C:notes.txt", [r"C:\work"])
    except ValueError as exc:
        assert "drive-relative" in str(exc)
    else:
        raise AssertionError("expected drive-relative path to be rejected")


def test_shell_server_allows_slash_style_cmd_options():
    shell_server._check_paths("dir /s", [r"C:\work"])


def test_shell_server_allows_http_urls_in_path_guard():
    shell_server._check_paths(
        'curl -s -o NUL -w "%{http_code}" http://localhost:3099/',
        [r"C:\work"],
    )
    shell_server._check_paths(
        "Invoke-WebRequest https://example.test/path/with/slashes?next=/status",
        [r"C:\work"],
    )


def test_shell_server_rejects_file_urls_outside_workspace():
    with pytest.raises(ValueError, match="outside allowed workspace"):
        shell_server._check_paths("curl file:///C:/Windows/win.ini", [r"C:\work"])


def test_shell_server_rejects_absolute_paths_inside_options():
    for command in (
        r"python script.py --config=C:\Windows\win.ini",
        r"powershell -File script.ps1 -LiteralPath:C:\Windows\win.ini",
    ):
        with pytest.raises(ValueError, match="outside allowed workspace"):
            shell_server._check_paths(command, [r"C:\work"])


def test_shell_server_rejects_absolute_paths_inside_wrapped_command_strings():
    with pytest.raises(ValueError, match="outside allowed workspace"):
        shell_server._check_paths(r'cmd /c "type C:\Windows\win.ini"', [r"C:\work"])


def test_shell_server_rejects_env_var_path_expansion():
    for command in (r"type %USERPROFILE%\secrets.txt", r"type $env:USERPROFILE\secrets.txt"):
        try:
            shell_server._check_paths(command, [r"C:\work"])
        except ValueError as exc:
            assert "environment-variable path expansion is not allowed" in str(exc)
        else:
            raise AssertionError(f"expected env-var expansion to be rejected: {command}")


def test_shell_server_rejects_windows_root_relative_paths():
    for command in ("Get-ChildItem /Windows", "Get-Content /Users"):
        try:
            shell_server._check_paths(command, [r"C:\work"])
        except ValueError as exc:
            assert "outside allowed workspace" in str(exc)
        else:
            raise AssertionError(f"expected root-relative path to be rejected: {command}")


def test_shell_server_rejects_new_file_under_symlinked_relative_directory(monkeypatch):
    roots = [r"C:\work"]
    original_canonical = shell_server._canonical
    existing = {
        original_canonical(r"C:\work"),
        original_canonical(r"C:\work\leak"),
    }
    canonical_map = {
        original_canonical(r"C:\work\leak"): original_canonical(r"C:\outside"),
    }

    def fake_lexists(path: str) -> bool:
        return original_canonical(path) in existing

    def fake_canonical(path: str) -> str:
        normalized = original_canonical(path)
        return canonical_map.get(normalized, normalized)

    monkeypatch.setattr(shell_server, "_path_lexists", fake_lexists)
    monkeypatch.setattr(shell_server, "_canonical", fake_canonical)

    try:
        shell_server._check_paths(r"echo hi > leak\new.txt", roots)
    except ValueError as exc:
        assert "outside allowed workspace" in str(exc)
    else:
        raise AssertionError("expected symlinked relative parent to be rejected")


def test_shell_server_rejects_attached_redirect_under_symlinked_relative_directory(monkeypatch):
    roots = [r"C:\work"]
    original_canonical = shell_server._canonical
    existing = {
        original_canonical(r"C:\work"),
        original_canonical(r"C:\work\leak"),
    }
    canonical_map = {
        original_canonical(r"C:\work\leak"): original_canonical(r"C:\outside"),
    }

    def fake_lexists(path: str) -> bool:
        return original_canonical(path) in existing

    def fake_canonical(path: str) -> str:
        normalized = original_canonical(path)
        return canonical_map.get(normalized, normalized)

    monkeypatch.setattr(shell_server, "_path_lexists", fake_lexists)
    monkeypatch.setattr(shell_server, "_canonical", fake_canonical)

    try:
        shell_server._check_paths(r"echo >leak\new.txt", roots)
    except ValueError as exc:
        assert "outside allowed workspace" in str(exc)
    else:
        raise AssertionError("expected attached symlinked relative parent to be rejected")


def test_shell_server_does_not_treat_quoted_comparison_as_redirect():
    shell_server._check_paths(r'echo "literal > C:\Windows\win.ini"', [r"C:\work"])


def test_shell_server_rejects_glob_under_symlinked_relative_directory(monkeypatch):
    roots = [r"C:\work"]
    original_canonical = shell_server._canonical
    existing = {
        original_canonical(r"C:\work"),
        original_canonical(r"C:\work\leak"),
    }
    canonical_map = {
        original_canonical(r"C:\work\leak"): original_canonical(r"C:\outside"),
    }

    def fake_lexists(path: str) -> bool:
        return original_canonical(path) in existing

    def fake_canonical(path: str) -> str:
        normalized = original_canonical(path)
        return canonical_map.get(normalized, normalized)

    monkeypatch.setattr(shell_server, "_path_lexists", fake_lexists)
    monkeypatch.setattr(shell_server, "_canonical", fake_canonical)

    try:
        shell_server._check_paths(r"type leak\*.txt", roots)
    except ValueError as exc:
        assert "outside allowed workspace" in str(exc)
    else:
        raise AssertionError("expected symlinked relative glob parent to be rejected")


def test_shell_server_allows_symlinked_relative_executable_after_cmd_wrapper(monkeypatch):
    roots = [r"C:\work"]
    original_canonical = shell_server._canonical
    existing = {
        original_canonical(r"C:\work"),
        original_canonical(r"C:\work\.venv\Scripts\python.exe"),
    }
    canonical_map = {
        original_canonical(r"C:\work\.venv\Scripts\python.exe"): original_canonical(r"C:\Python312\python.exe"),
    }

    def fake_lexists(path: str) -> bool:
        return original_canonical(path) in existing

    def fake_canonical(path: str) -> str:
        normalized = original_canonical(path)
        return canonical_map.get(normalized, normalized)

    monkeypatch.setattr(shell_server, "_path_lexists", fake_lexists)
    monkeypatch.setattr(shell_server, "_canonical", fake_canonical)

    shell_server._check_paths(r"cmd /c .venv\Scripts\python.exe server.py", roots)


def test_shell_server_allows_symlinked_relative_executable_in_command_position(monkeypatch):
    roots = [r"C:\work"]
    original_canonical = shell_server._canonical
    existing = {
        original_canonical(r"C:\work"),
        original_canonical(r"C:\work\.venv\Scripts\python.exe"),
    }
    canonical_map = {
        original_canonical(r"C:\work\.venv\Scripts\python.exe"): original_canonical(r"C:\Python312\python.exe"),
    }

    def fake_lexists(path: str) -> bool:
        return original_canonical(path) in existing

    def fake_canonical(path: str) -> str:
        normalized = original_canonical(path)
        return canonical_map.get(normalized, normalized)

    monkeypatch.setattr(shell_server, "_path_lexists", fake_lexists)
    monkeypatch.setattr(shell_server, "_canonical", fake_canonical)

    shell_server._check_paths(r".venv\Scripts\python.exe server.py", roots)


def test_shell_server_rejects_symlinked_relative_executable_as_file_argument(monkeypatch):
    roots = [r"C:\work"]
    original_canonical = shell_server._canonical
    existing = {
        original_canonical(r"C:\work"),
        original_canonical(r"C:\work\.venv\Scripts\python.exe"),
    }
    canonical_map = {
        original_canonical(r"C:\work\.venv\Scripts\python.exe"): original_canonical(r"C:\Python312\python.exe"),
    }

    def fake_lexists(path: str) -> bool:
        return original_canonical(path) in existing

    def fake_canonical(path: str) -> str:
        normalized = original_canonical(path)
        return canonical_map.get(normalized, normalized)

    monkeypatch.setattr(shell_server, "_path_lexists", fake_lexists)
    monkeypatch.setattr(shell_server, "_canonical", fake_canonical)

    with pytest.raises(ValueError, match="outside allowed workspace"):
        shell_server._check_paths(r"type .venv\Scripts\python.exe", roots)


def test_shell_server_checks_redirect_targets():
    shell_server._check_paths(r"echo hi > out.log 2>&1", [r"C:\work"])
    shell_server._check_paths(r"echo hi > NUL", [r"C:\work"])

    with pytest.raises(ValueError, match="outside allowed workspace"):
        shell_server._check_paths(r"echo hi > C:\Windows\win.ini", [r"C:\work"])


def test_shell_server_rejects_workspace_root_deletion():
    try:
        shell_server._check_remove_targets(r"rmdir C:\work", [r"C:\work"])
    except ValueError as exc:
        assert "workspace root" in str(exc)
    else:
        raise AssertionError("expected workspace root deletion to be rejected")


def test_shell_server_rejects_workspace_root_deletion_via_powershell_aliases():
    for command in (r"ri C:\work", r"Microsoft.PowerShell.Management\Remove-Item C:\work"):
        try:
            shell_server._check_remove_targets(command, [r"C:\work"])
        except ValueError as exc:
            assert "workspace root" in str(exc)
        else:
            raise AssertionError(f"expected workspace root deletion to be rejected: {command}")


def test_shell_server_rejects_runtime_expanded_deletion_targets():
    for command in (
        r"rmdir /s /q %CD%",
        r"Remove-Item $env:WORKSPACE",
        r"Remove-Item $PWD",
        r"Remove-Item $(Get-Location)",
        r"Remove-Item -Recurse -Force ${env:WORKSPACE}",
        r"Remove-Item ${PWD}",
        r"rmdir /s /q !CD!",
        r"del !WORKSPACE!",
    ):
        with pytest.raises(ValueError, match="runtime-expanded deletion targets"):
            shell_server._check_remove_targets(command, [r"C:\work"])


def test_shell_server_ignores_redirect_targets_when_checking_remove_targets():
    for command in (
        r"del old > %TEMP%\rm.log",
        r"Remove-Item old *> $env:TEMP\rm.log",
        r"Remove-Item old 2> $env:TEMP\err.log",
        r"Remove-Item old *>$env:TEMP\rm.log",
    ):
        shell_server._check_remove_targets(command, [r"C:\work"])


def test_shell_server_closes_child_stdin(monkeypatch):
    captured = {}

    class FakeProc:
        pid = 123
        returncode = 0

        def wait(self, timeout=None):
            return 0

    shell_server.configure(mode="host", workspace=[r"C:\work"])
    monkeypatch.setattr(shell_server, "_command_argv", lambda command: ["cmd.exe", "/c", command])
    monkeypatch.setattr(shell_server, "_check_blocked", lambda command: None)
    monkeypatch.setattr(shell_server, "_check_paths", lambda command, roots: None)
    monkeypatch.setattr(shell_server, "_check_remove_targets", lambda command, roots: None)

    def fake_popen(*args, **kwargs):
        captured.update(kwargs)
        return FakeProc()

    monkeypatch.setattr(shell_server.subprocess, "Popen", fake_popen)

    result = shell_server.shell("echo ok", "smoke test")

    assert "[exit code: 0]" in result
    assert captured["stdin"] is subprocess.DEVNULL


def test_shell_server_execution_does_not_run_workspace_path_guard(monkeypatch):
    class FakeProc:
        pid = 123
        returncode = 0

        def wait(self, timeout=None):
            return 0

    shell_server.configure(mode="host", workspace=[r"C:\work"])
    monkeypatch.setattr(shell_server, "_command_argv", lambda command: ["cmd.exe", "/c", command])
    monkeypatch.setattr(
        shell_server,
        "_check_paths",
        lambda command, roots: (_ for _ in ()).throw(AssertionError("_check_paths should not be called")),
    )
    monkeypatch.setattr(shell_server, "_check_remove_targets", lambda command, roots: None)
    monkeypatch.setattr(shell_server.subprocess, "Popen", lambda *args, **kwargs: FakeProc())

    result = shell_server.shell(r"type C:\Windows\win.ini", "verify path guard is not used")

    assert "[exit code: 0]" in result


def test_shell_server_host_runtime_dir_is_cleaned(monkeypatch, tmp_path):
    captured = {}
    runtime_dir = tmp_path / "runtime"

    class FakeProc:
        pid = 123
        returncode = 0

        def wait(self, timeout=None):
            return 0

    shell_server.configure(mode="host", workspace=[r"C:\work"])
    monkeypatch.setenv("USERPROFILE", r"C:\Users\real-user")
    monkeypatch.setattr(shell_server, "_command_argv", lambda command: ["cmd.exe", "/c", command])
    monkeypatch.setattr(shell_server, "_check_blocked", lambda command: None)
    monkeypatch.setattr(shell_server, "_check_paths", lambda command, roots: None)
    monkeypatch.setattr(shell_server, "_check_remove_targets", lambda command, roots: None)
    monkeypatch.setattr(shell_server.tempfile, "mkdtemp", lambda prefix: str(runtime_dir))

    def fake_popen(*args, **kwargs):
        captured.update(kwargs)
        return FakeProc()

    monkeypatch.setattr(shell_server.subprocess, "Popen", fake_popen)

    result = shell_server.shell("echo ok", "smoke test")

    assert "[exit code: 0]" in result
    assert captured["cwd"] == r"C:\work"
    assert captured["env"]["TEMP"] == str(runtime_dir / "tmp")
    assert captured["env"]["USERPROFILE"] == r"C:\Users\real-user"
    assert not runtime_dir.exists()


def test_shell_server_timeout_does_not_wait_forever_when_termination_fails(monkeypatch):
    class FakeProc:
        pid = 123
        returncode = None

        def poll(self):
            return None

        def kill(self):
            return None

        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired(["cmd.exe"], timeout)

    shell_server.configure(mode="host", workspace=[r"C:\work"])
    monkeypatch.setattr(shell_server, "_command_argv", lambda command: ["cmd.exe", "/c", command])
    monkeypatch.setattr(shell_server, "_check_blocked", lambda command: None)
    monkeypatch.setattr(shell_server, "_check_paths", lambda command, roots: None)
    monkeypatch.setattr(shell_server, "_check_remove_targets", lambda command, roots: None)
    monkeypatch.setattr(shell_server.subprocess, "Popen", lambda *args, **kwargs: FakeProc())
    monkeypatch.setattr(shell_server.subprocess, "run", lambda *args, **kwargs: None)

    result = shell_server.shell("long running", "verify timeout handling", timeout=1)

    assert result == "[timed out after 1s; process could not be terminated]"


def test_shell_server_does_not_use_pipe_communicate_for_output_capture(monkeypatch, tmp_path):
    captured = {}
    runtime_dir = tmp_path / "runtime"

    class FakeProc:
        pid = 123
        returncode = 0

        def wait(self, timeout=None):
            return 0

        def communicate(self, timeout):
            raise AssertionError("communicate should not be used for shell output capture")

    shell_server.configure(mode="host", workspace=[r"C:\work"])
    monkeypatch.setattr(shell_server, "_command_argv", lambda command: ["cmd.exe", "/c", command])
    monkeypatch.setattr(shell_server, "_check_blocked", lambda command: None)
    monkeypatch.setattr(shell_server, "_check_paths", lambda command, roots: None)
    monkeypatch.setattr(shell_server, "_check_remove_targets", lambda command, roots: None)
    monkeypatch.setattr(shell_server.tempfile, "mkdtemp", lambda prefix: str(runtime_dir))

    def fake_popen(*args, **kwargs):
        captured.update(kwargs)
        stdout_file = kwargs["stdout"]
        stdout_file.write("started\n")
        stdout_file.flush()
        return FakeProc()

    monkeypatch.setattr(shell_server.subprocess, "Popen", fake_popen)

    result = shell_server.shell("start server", "verify output capture does not wait on inherited pipes", timeout=1)

    assert "started" in result
    assert "[exit code: 0]" in result
    assert captured["stdout"] is not subprocess.PIPE
    assert captured["stderr"] is not subprocess.PIPE


def test_shell_server_rejects_blank_explanation():
    assert shell_server.shell("echo ok", "") == "Error: explanation is required and must be non-empty"
    assert shell_server.shell("echo ok", "   ") == "Error: explanation is required and must be non-empty"
