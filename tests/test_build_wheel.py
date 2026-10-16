from __future__ import annotations

import asyncio
import importlib
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import build_wheel, check_wheel_runtime

WHEEL_NAME = "austere-0.7.0-cp312-cp312-test.whl"


@pytest.fixture
def build_commands(monkeypatch, tmp_path):
    monkeypatch.setattr(build_wheel, "ROOT", tmp_path)
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        if command[:2] == ["uv", "build"]:
            assert kwargs == {"cython": "--cython" in sys.argv}
            output = Path(command[-1])
            output.mkdir()
            (output / WHEEL_NAME).write_bytes(b"new wheel")

    monkeypatch.setattr(build_wheel, "_run", run)
    return commands


@pytest.mark.parametrize("cython", [False, True])
@pytest.mark.parametrize("platform, python_path", [("darwin", "bin/python"), ("win32", "Scripts/python.exe")])
def test_build_validates_only_new_wheel_before_publication(
    monkeypatch, tmp_path, build_commands, platform, python_path, cython
):
    output = tmp_path / "dist"
    output.mkdir()
    old_wheel = output / "old.whl"
    old_wheel.write_bytes(b"old wheel")
    monkeypatch.setattr(sys, "platform", platform)
    args = ["build_wheel.py", "--skip-clean", *(["--cython"] if cython else [])]
    monkeypatch.setattr(sys, "argv", args)
    run = build_wheel._run

    def check_publication(command, **kwargs):
        assert not (output / WHEEL_NAME).exists()
        run(command, **kwargs)

    monkeypatch.setattr(build_wheel, "_run", check_publication)
    assert build_wheel.main() == 0

    build, structure, venv, install, runtime = build_commands
    wheel_dir = Path(build[-1])
    wheel = wheel_dir / WHEEL_NAME
    environment = wheel_dir.parent / "venv"
    python = str(environment / python_path)
    assert build == ["uv", "build", "--wheel", "--python", sys.executable, "--out-dir", str(wheel_dir)]
    mode_args = [] if cython else ["--pure-python"]
    assert structure == [sys.executable, "scripts/check_platform_wheel.py", str(wheel), *mode_args]
    assert venv == ["uv", "venv", "--no-project", "--python", sys.executable, str(environment)]
    assert install == ["uv", "pip", "install", "--python", python, str(wheel)]
    assert runtime == [python, "-I", str(tmp_path / "scripts/check_wheel_runtime.py"), *mode_args]
    assert (output / WHEEL_NAME).read_bytes() == b"new wheel"
    assert old_wheel.read_bytes() == b"old wheel"
    assert not wheel_dir.parent.exists()


@pytest.mark.parametrize("failure_index", range(5))
def test_build_failure_propagates_without_publishing(monkeypatch, tmp_path, build_commands, failure_index):
    monkeypatch.setattr(sys, "argv", ["build_wheel.py", "--skip-clean", "--out-dir", "checked"])
    run = build_wheel._run

    def fail(command, **kwargs):
        run(command, **kwargs)
        if len(build_commands) - 1 == failure_index:
            raise subprocess.CalledProcessError(7, command)

    monkeypatch.setattr(build_wheel, "_run", fail)
    with pytest.raises(subprocess.CalledProcessError) as raised:
        build_wheel.main()
    assert raised.value.returncode == 7
    assert len(build_commands) == failure_index + 1
    assert not (tmp_path / "checked").exists()
    assert not Path(build_commands[0][-1]).parent.exists()


@pytest.mark.parametrize("wheel_count", [0, 2])
def test_build_rejects_ambiguous_artifacts(monkeypatch, tmp_path, build_commands, wheel_count):
    monkeypatch.setattr(sys, "argv", ["build_wheel.py", "--skip-clean"])

    def run(command, **kwargs):
        build_commands.append(command)
        output = Path(command[-1])
        output.mkdir()
        for index in range(wheel_count):
            (output / f"wheel-{index}.whl").write_bytes(b"wheel")

    monkeypatch.setattr(build_wheel, "_run", run)
    with pytest.raises(RuntimeError, match=f"expected one built wheel, found {wheel_count}"):
        build_wheel.main()
    assert len(build_commands) == 1
    assert not (tmp_path / "dist").exists()
    assert not Path(build_commands[0][-1]).parent.exists()


@pytest.mark.parametrize("cython", [False, True])
def test_skip_content_check_still_checks_installed_runtime(monkeypatch, tmp_path, build_commands, cython):
    args = ["build_wheel.py", "--skip-clean", "--skip-check", "--out-dir", "checked"]
    if cython:
        args.append("--cython")
    monkeypatch.setattr(sys, "argv", args)
    assert build_wheel.main() == 0
    assert len(build_commands) == 4
    assert build_commands[-1][1] == "-I"
    assert ("--pure-python" in build_commands[-1]) is not cython
    assert (tmp_path / "checked" / WHEEL_NAME).is_file()


@pytest.mark.parametrize("out_dir", [None, "checked"])
def test_clean_option_preserves_existing_scope(monkeypatch, build_commands, out_dir):
    args = ["build_wheel.py"]
    if out_dir is not None:
        args.extend(["--out-dir", out_dir])
    monkeypatch.setattr(sys, "argv", args)
    assert build_wheel.main() == 0
    expected = [sys.executable, "scripts/clean_build.py"]
    if out_dir is None:
        expected.append("--include-dist")
    assert build_commands[0] == expected


@pytest.mark.parametrize(
    "module_name, check",
    [
        ("austere.tui.transcript.viewport", check_wheel_runtime._check_transcript),
        ("austere.app.runtime.recovery", check_wheel_runtime._check_recovery),
        ("austere.core.context.history_metadata", check_wheel_runtime._check_history_metadata),
    ],
)
def test_runtime_check_expectations_also_hold_for_source(monkeypatch, module_name, check):
    # Exercise the assertions separately from the extension-origin gate.
    monkeypatch.setattr(check_wheel_runtime, "_compiled_module", importlib.import_module)
    check(importlib.import_module(module_name))


def test_research_check_uses_utf8_under_legacy_pipe_encoding(monkeypatch):
    actual_run = subprocess.run
    calls = []
    bootstrap = (
        "import runpy, sys\n"
        "if not sys.flags.utf8_mode:\n"
        "    for stream in (sys.stdin, sys.stdout, sys.stderr):\n"
        "        stream.reconfigure(encoding='cp1252')\n"
        "sys.argv = sys.argv[1:]\n"
        "runpy.run_path(sys.argv[0], run_name='__main__')\n"
    )

    def run(command, **kwargs):
        calls.append(command)
        script_index = next(index for index, arg in enumerate(command) if arg.endswith("research.py"))
        # Simulate Windows pipe defaults on any host, but honor the caller's
        # explicit encoding and interpreter flags. Execute the real script.
        kwargs.setdefault("encoding", "cp1252")
        options = command[1:script_index]
        # CPython uses the first UTF-8 mode option, so do not override an
        # explicit selection with the simulated legacy default.
        if "utf8" not in options:
            options = ["-X", "utf8=0", *options]
        return actual_run([command[0], *options, "-c", bootstrap, *command[script_index:]], **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    asyncio.run(check_wheel_runtime._check_research())
    assert calls


@pytest.mark.skipif(sys.platform != "win32", reason="Windows installed-shell check")
def test_windows_shell_runtime_check_also_holds_for_source():
    check_wheel_runtime._check_windows_shell()


def test_runtime_check_rejects_source_modules():
    with pytest.raises(RuntimeError, match="expected a compiled extension"):
        check_wheel_runtime._compiled_module("austere.tui.transcript.viewport")


def test_pure_runtime_check_rejects_editable_checkout():
    with pytest.raises(AssertionError, match="requires a non-editable installed wheel"):
        check_wheel_runtime._check_installation(pure_python=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "check",
    [check_wheel_runtime._check_llm_clients, check_wheel_runtime._check_mcp_client, check_wheel_runtime._check_host],
)
async def test_dependency_runtime_checks_with_real_sdks(check):
    await check()


@pytest.mark.parametrize("cython", [False, True])
@pytest.mark.parametrize("parent_mode", [None, "0", "1"])
def test_subprocesses_fail_closed_and_keep_build_environment(monkeypatch, tmp_path, cython, parent_mode):
    monkeypatch.setattr(build_wheel, "ROOT", tmp_path)
    monkeypatch.delenv("UV_CACHE_DIR", raising=False)
    if parent_mode is None:
        monkeypatch.delenv("AUSTERE_BUILD_CYTHON", raising=False)
    else:
        monkeypatch.setenv("AUSTERE_BUILD_CYTHON", parent_mode)
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        raise subprocess.CalledProcessError(3, command)

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(subprocess.CalledProcessError):
        build_wheel._run(["uv", "build"], cython=cython)
    command, options = calls[0]
    assert command == ["uv", "build"]
    assert options["check"] is True
    assert options["cwd"] == tmp_path
    assert options["env"]["AUSTERE_BUILD_CYTHON"] == ("1" if cython else "0")
    assert options["env"]["UV_CACHE_DIR"] == ".cache/uv"
