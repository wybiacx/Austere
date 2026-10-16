import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from austere.core.tools.implementations.shell import posix as bash_server
from tests.helpers.shell_sandbox import _text, requires_sandbox


@pytest.fixture
def shell_state(tmp_path):
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)
    yield
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=False)


@pytest.fixture(params=["linux_default", "custom"])
def cache_check(request, screenshot):
    body = (Path(screenshot.__file__).parents[1] / "SKILL.md").read_text(encoding="utf-8")
    default = re.search(r"\| Linux \| `([^`]+)` \|", body).group(1)
    cache = (
        Path(os.path.expandvars(default)) if request.param == "linux_default" else Path.home() / "custom browser cache"
    )
    return cache, documented_argv(body, cache)


def documented_argv(body, cache):
    block = re.findall(r"```bash\n(.*?)\n```", body, flags=re.DOTALL)[0]
    argv = shlex.split(block.replace("<absolute-cache>", str(cache)).replace("<python>", sys.executable))
    assert argv[0] == f"PLAYWRIGHT_BROWSERS_PATH={cache}"
    assert argv[1:3] == [sys.executable, "-c"]
    assert cache.is_absolute()
    return argv


def run_check(argv, env):
    name, value = argv[0].split("=", 1)
    result = subprocess.run(argv[1:], env={**env, name: value}, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def marker_for(data):
    # A representative downloaded asset, not a fake browser executable or a real download.
    return Path(data["executable"]).parent / ".cache-regression-marker"


def with_asset_read(argv):
    program = argv[-1] + (
        "\nassert (executable.parent / '.cache-regression-marker').read_text(encoding='utf-8') == 'prepared asset'\n"
    )
    return [*argv[:-1], program]


@pytest.mark.skipif(os.name == "nt", reason="POSIX documented cache and sandbox environment")
@pytest.mark.parametrize("minimal_env", [False, True])
def test_documented_check_survives_distinct_runtime_cleanup(
    cache_check, shell_state, tmp_path, monkeypatch, minimal_env
):
    cache, argv = cache_check
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "wrong inherited cache"))
    bash_server.configure(mode="host", workspace=[str(tmp_path)], minimal_env=minimal_env)
    assert_cache_survives_cleanup(
        cache,
        argv,
        tmp_path,
        lambda directory: bash_server._build_env(str(tmp_path), sandbox=True, runtime_dir=directory),
        "XDG_CACHE_HOME",
    )


@pytest.mark.skipif(os.name != "nt", reason="Windows native cache and minimum environment")
@pytest.mark.parametrize("cache_kind", ["localappdata", "home-fallback", "custom"])
@pytest.mark.parametrize("minimal_env", [False, True])
def test_windows_cache_survives_distinct_runtime_cleanup(screenshot, tmp_path, monkeypatch, cache_kind, minimal_env):
    from austere.core.tools.implementations.shell import windows

    body = (Path(screenshot.__file__).parents[1] / "SKILL.md").read_text(encoding="utf-8")
    default = re.search(r"\| Windows \| `([^`]+)`", body).group(1)
    if cache_kind == "localappdata":
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local app data"))
        cache = Path(os.path.expandvars(default))
    elif cache_kind == "home-fallback":
        monkeypatch.delenv("LOCALAPPDATA", raising=False)
        fallback = re.search(r"home plus `([^`]+)` if unset", body).group(1)
        cache = Path.home() / fallback
    else:
        cache = tmp_path / "custom browser cache"
    argv = documented_argv(body, cache)
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "wrong inherited cache"))
    tools = windows.WindowsExecutionToolset(workspace=[str(tmp_path)], minimal_env=minimal_env)
    assert_cache_survives_cleanup(
        cache,
        argv,
        tmp_path,
        lambda directory: tools._call(windows._build_env, str(tmp_path), runtime_dir=directory),
        "TIKTOKEN_CACHE_DIR",
    )


def assert_cache_survives_cleanup(cache, argv, tmp_path, build_env, runtime_cache_key):
    with TemporaryDirectory(dir=tmp_path, prefix="first-runtime-") as first:
        env = build_env(first)
        first_cache = Path(env[runtime_cache_key])
        before = run_check(argv, env)
        assert Path(before["executable"]).is_relative_to(cache)
        assert not cache.is_relative_to(first_cache)
        assert not before["installed"] and not cache.exists()
        marker = marker_for(before)
        marker.parent.mkdir(parents=True)
        marker.write_text("prepared asset", encoding="utf-8")
    assert not Path(first).exists()
    with TemporaryDirectory(dir=tmp_path, prefix="second-runtime-") as second:
        env = build_env(second)
        assert Path(env[runtime_cache_key]) != first_cache
        after = run_check(with_asset_read(argv), env)
        assert after == before
        assert marker_for(after).read_text(encoding="utf-8") == "prepared asset"
    assert not Path(second).exists() and marker.is_file()


@requires_sandbox
@pytest.mark.parametrize("minimal_env", [False, True])
def test_cache_survives_separate_bash_calls(cache_check, shell_state, tmp_path, monkeypatch, minimal_env):
    cache, argv = cache_check
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "wrong inherited cache"))
    bash_server.configure(mode="sandbox", workspace=[str(tmp_path)], minimal_env=minimal_env)
    runtime_dirs = []
    mkdtemp = bash_server.tempfile.mkdtemp

    def track_runtime(*args, **kwargs):
        result = mkdtemp(*args, **kwargs)
        runtime_dirs.append(Path(result))
        return result

    monkeypatch.setattr(bash_server.tempfile, "mkdtemp", track_runtime)
    name, value = argv[0].split("=", 1)
    prefix = f"{name}={shlex.quote(value)} "

    def check(*, read_asset=False):
        command = prefix + shlex.join((with_asset_read(argv) if read_asset else argv)[1:])
        output = _text(bash_server.bash(command, "check persistent screenshot cache"))
        assert "[exit code: 0]" in output, output
        return json.loads(output.splitlines()[0])

    before = check()
    assert not before["installed"] and not cache.exists()
    marker = marker_for(before)
    assert marker.is_relative_to(cache)
    # Model the separately approved preparation step without downloading a browser.
    prepare = (
        "import os; from pathlib import Path; "
        f"marker = Path(os.environ['PLAYWRIGHT_BROWSERS_PATH']) / {str(marker.relative_to(cache))!r}; "
        "marker.parent.mkdir(parents=True); marker.write_text('prepared asset', encoding='utf-8')"
    )
    result = bash_server.bash(
        prefix + shlex.join([sys.executable, "-c", prepare]), "prepare isolated test asset", sandbox=False
    )
    assert "[exit code: 0]" in _text(result), _text(result)
    assert check(read_asset=True) == before
    assert marker.read_text(encoding="utf-8") == "prepared asset"
    assert len(runtime_dirs) == len(set(runtime_dirs)) == 3
    assert all(not directory.exists() for directory in runtime_dirs)
    assert all(not cache.is_relative_to(directory) for directory in runtime_dirs)
