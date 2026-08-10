from __future__ import annotations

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
