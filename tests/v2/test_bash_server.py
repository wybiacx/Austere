from __future__ import annotations

import pytest

from core_v2.mcp.servers import bash_server


def test_bash_server_marks_common_secret_env_names_sensitive():
    assert bash_server._is_sensitive("OPENAI_API_KEY") is True
    assert bash_server._is_sensitive("DEEPSEEK_API_KEY") is True
    assert bash_server._is_sensitive("OPENROUTER_API_KEY") is True
    assert bash_server._is_sensitive("TAVILY_API_KEY") is True
    assert bash_server._is_sensitive("FOO_TOKEN") is True
    assert bash_server._is_sensitive("MY_DSN") is True
    assert bash_server._is_sensitive("PATH") is False
    assert bash_server._is_sensitive("HOME") is False


def test_bash_server_default_env_filters_sensitive_values(monkeypatch, tmp_path):
    monkeypatch.setattr(bash_server, "_minimal_env", False)
    monkeypatch.setenv("OPENAI_API_KEY", "secret")
    monkeypatch.setenv("FOO_TOKEN", "secret")
    monkeypatch.setenv("SAFE_VALUE", "ok")

    env = bash_server._build_env(str(tmp_path), sandbox=False)

    assert "OPENAI_API_KEY" not in env
    assert "FOO_TOKEN" not in env
    assert env["SAFE_VALUE"] == "ok"


def test_bash_server_host_env_forces_home_and_tmpdir_to_workspace(monkeypatch, tmp_path):
    monkeypatch.setattr(bash_server, "_minimal_env", False)
    monkeypatch.setenv("HOME", "/Users/real-user")
    monkeypatch.setenv("TMPDIR", "/var/folders/system-temp")

    env = bash_server._build_env(str(tmp_path), sandbox=False)

    assert env["HOME"] == str(tmp_path)
    assert env["TMPDIR"] == str(tmp_path)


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


def test_bash_server_sandbox_mode_requires_unshare(monkeypatch, capsys):
    monkeypatch.setattr(bash_server, "_UNSHARE_AVAILABLE", False)
    monkeypatch.setattr("sys.argv", ["bash_server", "--mode", "sandbox"])

    with pytest.raises(SystemExit) as excinfo:
        bash_server.main()

    assert excinfo.value.code == 1
    err = capsys.readouterr().err
    assert "unshare" in err
    assert "sandbox" in err
