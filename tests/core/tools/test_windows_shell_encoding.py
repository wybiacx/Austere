from __future__ import annotations

import ctypes
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.implementations.shell import windows

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows shell integration tests")
TEXT = "你好，世界！"


@pytest.fixture(params=["pwsh", "powershell.exe", "cmd.exe"])
def backend(request, monkeypatch, tmp_path):
    executable = shutil.which(request.param)
    if executable is None:
        pytest.skip(f"{request.param} is not installed")
    prefix = (
        [executable, "/d", "/s", "/c"]
        if request.param == "cmd.exe"
        else [executable, "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command"]
    )
    monkeypatch.setattr(windows, "_command_argv", lambda command: [*prefix, command])
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setenv("PYTHONIOENCODING", "cp936")
    (tmp_path / "emit.py").write_text(
        "import sys\ns='\\u4f60\\u597d\\uff0c\\u4e16\\u754c\\uff01'\nprint(s); print(s, file=sys.stderr)\n",
        encoding="utf-8",
    )
    return request.param, prefix


def _output(command: str, background: bool) -> str:
    if not background:
        result = windows.shell(command, "test Windows encoding", timeout=15)
        return result.text if isinstance(result, ToolResult) else result
    started = windows.shell(command, "test Windows encoding", run_in_background=True)
    match = re.search(r"task '([^']+)'", started)
    assert match, started
    task_id = match[1]
    try:
        result = windows.shell_output(task_id, wait=15)
        assert isinstance(result, ToolResult)
        assert result.output.background_status == "exited with code 0"
        return result.data["output"]
    finally:
        windows.shell_kill(task_id)


@pytest.mark.parametrize("minimal", [False, True])
@pytest.mark.parametrize("background", [False, True])
@pytest.mark.parametrize("source", ["builtin", "python", "unicode"])
def test_windows_utf8_output(backend, tmp_path, minimal, background, source):
    name, _ = backend
    payload = TEXT
    if source == "unicode":
        payload += "\U0001f600\u20ac"
        (tmp_path / "emit.py").write_text(
            f"import sys\nprint({ascii(payload)}); print({ascii(payload)},file=sys.stderr)\n", encoding="utf8"
        )
    windows.configure(mode="host", workspace=[str(tmp_path)], minimal_env=minimal, preserve_full_output=True)
    before = ctypes.windll.kernel32.GetConsoleOutputCP()
    command = f"echo {TEXT}" if source == "builtin" else "python emit.py"
    result = _output(command, background)
    expected = payload + "\n"
    if source != "builtin":
        expected += ("" if background else "[stderr]\n") + payload + "\n"
    if not background:
        expected += "[exit code: 0]"
    assert result == expected, name
    assert ctypes.windll.kernel32.GetConsoleOutputCP() == before
    assert os.environ["PYTHONIOENCODING"] == "cp936"


@pytest.mark.parametrize(
    "command",
    [
        "Write-Output before; exit 7",
        "cmd /c exit 7",
        "Write-Error boom",
        "Write-Error boom; Write-Output after",
        'throw "boom"',
        'param($x="ok") Write-Output $x',
        'using namespace System.Text; Write-Output ([StringBuilder]::new("ok").ToString())',
        "using module ./local.psm1; Get-ProbeValue",
        "#requires -Version 99.0\nWrite-Output baseline",
        "Write-Output ([bool]$PSScriptRoot); Write-Output ([bool]$PSCommandPath)",
        "begin { 'begin' } process { 'process' } end { 'end' }",
        "process { 'process' }",
        "Write-Output before; return; Write-Output after",
        "cmd /c exit 7; Write-Output $LASTEXITCODE",
        "Write-Output $MyInvocation.InvocationName; Write-Output $MyInvocation.MyCommand.CommandType",
        "Write-Output ok # " + "x" * 25_000,
        'Write-Output "a\'b`"c" # trailing comment',
    ],
    ids=lambda command: command[:45],
)
def test_powershell_command_semantics(backend, tmp_path, command):
    name, prefix = backend
    if name == "cmd.exe":
        pytest.skip("PowerShell grammar")
    (tmp_path / "local.psm1").write_text(
        "function Get-ProbeValue { 'module-ok' }; Export-ModuleMember -Function Get-ProbeValue\n", encoding="utf-8"
    )
    baseline = subprocess.run([*prefix, command], cwd=tmp_path, capture_output=True, timeout=15)
    windows.configure(mode="host", workspace=[str(tmp_path)], preserve_full_output=True)
    result = _output(command, False)
    stdout = baseline.stdout.decode("utf-8").replace("\r\n", "\n").rstrip()
    assert result.startswith(stdout) if stdout else True
    assert result.endswith(f"[exit code: {baseline.returncode}]")
    assert ("[stderr]" in result) == bool(baseline.stderr)


@pytest.mark.parametrize("background", [False, True])
def test_invalid_bytes_warn_without_changing_exit_code(backend, tmp_path, background):
    from austere.core.tools.implementations.shell.runner import OUTPUT_ENCODING_DATA_KEY, OUTPUT_ENCODING_HINT

    (tmp_path / "bad.py").write_text("import os\nos.write(1, b'bad\\xff\\n')\n", encoding="utf8")
    windows.configure(mode="host", workspace=[str(tmp_path)], preserve_full_output=True)
    if background:
        started = windows.shell("python bad.py", "test invalid UTF-8", run_in_background=True)
        tid = re.search(r"task '([^']+)'", started)[1]
        try:
            result = windows.shell_output(tid, wait=15)
            assert result.data["output"] == "bad\ufffd\n"
            assert result.output.background_status == "exited with code 0"
            assert Path(windows._background_tasks[tid].log_path).read_bytes() == b"bad\xff\n"
        finally:
            windows.shell_kill(tid)
    else:
        result = windows.shell("python bad.py", "test invalid UTF-8")
        assert result.exit_code == 0
        assert "[exit code: 0]" in result.text
    assert result.data[OUTPUT_ENCODING_DATA_KEY] is True
    assert result.text.count(OUTPUT_ENCODING_HINT) == 1


def test_invalid_bytes_are_reported_on_timeout(backend, tmp_path):
    from austere.core.tools.implementations.shell.runner import OUTPUT_ENCODING_HINT

    (tmp_path / "bad.py").write_text("import os,time\nos.write(1,b'bad\\xff\\n'); time.sleep(30)\n", encoding="utf8")
    windows.configure(mode="host", workspace=[str(tmp_path)])
    result = windows.shell("python bad.py", "test timeout diagnostics", timeout=2)
    assert "process killed" in result.text
    assert OUTPUT_ENCODING_HINT in result.text


def _pid_alive(pid):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        if ctypes.get_last_error() == 87:
            return False
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        code = ctypes.c_ulong()
        assert kernel.GetExitCodeProcess(handle, ctypes.byref(code))
        return code.value == 259
    finally:
        kernel.CloseHandle(handle)


@pytest.mark.parametrize("background", [False, True])
def test_timeout_and_kill_remove_process_tree(backend, tmp_path, background):
    import json

    (tmp_path / "sleeper.py").write_text("import os,time\nprint(os.getpid(),flush=True); time.sleep(30)\n")
    (tmp_path / "tree.py").write_text(
        "import json,os,pathlib,subprocess,sys\n"
        "p=subprocess.Popen([sys.executable,'sleeper.py'],stdout=subprocess.PIPE,text=True)\n"
        "child=int(p.stdout.readline())\n"
        "pathlib.Path('pids.json').write_text(json.dumps([os.getpid(),child]))\n"
        "print('ready',flush=True); p.wait()\n",
        encoding="utf8",
    )
    windows.configure(mode="host", workspace=[str(tmp_path)], preserve_full_output=True)
    try:
        if background:
            started = windows.shell("python tree.py", "test process tree cleanup", run_in_background=True)
            tid = re.search(r"task '([^']+)'", started)[1]
            task = windows._background_tasks[tid]
            try:
                result = windows.shell_output(tid, wait=3)
                assert "ready" in result.data["output"]
                assert not (Path(task.task_dir) / "command.json").exists()
            finally:
                windows.shell_kill(tid)
            assert not Path(task.task_dir).exists()
        else:
            result = windows.shell("python tree.py", "test process tree cleanup", timeout=3)
            assert "ready" in result
            assert "process killed" in result
        pids = json.loads((tmp_path / "pids.json").read_text())
        assert len(pids) == 2
        assert not any(_pid_alive(pid) for pid in pids)
    finally:
        if (tmp_path / "pids.json").exists():
            for pid in json.loads((tmp_path / "pids.json").read_text()):
                if _pid_alive(pid):
                    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=10)


def test_background_split_utf8_and_crlf_across_reads(backend, tmp_path):
    (tmp_path / "split.py").write_text(
        "import os,time\n"
        f"for value in ({ascii(TEXT)}+'\\r\\n').encode('utf8'):\n"
        " os.write(1,bytes([value])); time.sleep(.15)\n",
        encoding="utf8",
    )
    windows.configure(mode="host", workspace=[str(tmp_path)], preserve_full_output=True)
    started = windows.shell("python split.py", "test byte boundaries", run_in_background=True)
    tid = re.search(r"task '([^']+)'", started)[1]
    try:
        first = windows.shell_output(tid, wait=1)
        second = windows.shell_output(tid, wait=15)
        assert first.data["output"]
        assert first.data["output"] != TEXT + "\n"
        assert first.data["output"] + second.data["output"] == TEXT + "\n"
        assert "[encoding warning]" not in first.text + second.text
    finally:
        windows.shell_kill(tid)


def test_profile_is_not_loaded(backend, tmp_path):
    for folder in ("PowerShell", "WindowsPowerShell"):
        profile = Path(os.environ["USERPROFILE"]) / "Documents" / folder / "profile.ps1"
        profile.parent.mkdir(parents=True, exist_ok=True)
        profile.write_text("throw 'profile must not load'\n", encoding="utf8")
    windows.configure(mode="host", workspace=[str(tmp_path)])
    assert _output(f"echo {TEXT}", False) == TEXT + "\n[exit code: 0]"


def test_concurrent_tasks_have_independent_console_code_pages(backend, tmp_path):
    (tmp_path / "change.py").write_text(
        "import ctypes,pathlib,time\n"
        "assert ctypes.windll.kernel32.SetConsoleOutputCP(936)\n"
        "pathlib.Path('ready').touch()\n"
        "deadline=time.monotonic()+10\n"
        "while not pathlib.Path('done').exists():\n"
        " assert time.monotonic()<deadline\n"
        " time.sleep(.01)\n",
        encoding="utf8",
    )
    (tmp_path / "observe.py").write_text(
        "import ctypes,pathlib,time\n"
        "deadline=time.monotonic()+10\n"
        "while not pathlib.Path('ready').exists():\n"
        " assert time.monotonic()<deadline\n"
        " time.sleep(.01)\n"
        "print(ctypes.windll.kernel32.GetConsoleOutputCP())\n"
        "pathlib.Path('done').touch()\n",
        encoding="utf8",
    )
    windows.configure(mode="host", workspace=[str(tmp_path)], preserve_full_output=True)
    before = ctypes.windll.kernel32.GetConsoleOutputCP()
    tasks = []
    try:
        for script in ("change.py", "observe.py"):
            started = windows.shell(f"python {script}", "test console isolation", run_in_background=True)
            tasks.append(re.search(r"task '([^']+)'", started)[1])
        observed = windows.shell_output(tasks[1], wait=15)
        assert observed.data["output"] == "65001\n"
        changed = windows.shell_output(tasks[0], wait=15)
        assert changed.output.background_status == "exited with code 0"
        assert ctypes.windll.kernel32.GetConsoleOutputCP() == before
    finally:
        for tid in tasks:
            windows.shell_kill(tid)


def test_high_bit_windows_exit_code_is_preserved(backend, tmp_path):
    name, prefix = backend
    command = "exit /b -1073741819" if name == "cmd.exe" else "exit -1073741819"
    baseline = subprocess.run([*prefix, command], cwd=tmp_path, capture_output=True, timeout=15)
    windows.configure(mode="host", workspace=[str(tmp_path)])
    assert _output(command, False) == f"[exit code: {baseline.returncode}]"
    assert baseline.returncode == 0xC0000005


def test_launch_without_parent_console(tmp_path):
    root = Path(__file__).resolve().parents[3]
    code = (
        f"import sys; sys.path.insert(0,{str(root)!r}); "
        "from austere.core.tools.implementations.shell.windows import WindowsExecutionToolset; "
        f"t=WindowsExecutionToolset(workspace=[{str(tmp_path)!r}]); "
        f"print(ascii(t.shell('echo {TEXT}','detached host check')))"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", code],
        creationflags=subprocess.DETACHED_PROCESS,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.decode("ascii").strip() == ascii(TEXT + "\n[exit code: 0]")
