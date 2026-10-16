"""Standalone, stdlib-only Windows shell launcher; kept as .py in compiled wheels."""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
from pathlib import Path


def _configure_console() -> None:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    for name in ("SetConsoleCP", "SetConsoleOutputCP"):
        setter = getattr(kernel, name)
        setter.argtypes = [ctypes.c_uint]
        setter.restype = ctypes.c_int
        if not setter(65001):
            raise ctypes.WinError(ctypes.get_last_error())


def main(args: list[str] | None = None) -> int:
    args = sys.argv[1:] if args is None else args
    stage = "read launch payload"
    try:
        if len(args) != 1:
            raise ValueError("expected one payload path")
        payload = Path(args[0])
        try:
            argv = json.loads(payload.read_text(encoding="utf-8"))
        finally:
            payload.unlink(missing_ok=True)
        if not isinstance(argv, list) or not argv or not all(isinstance(arg, str) for arg in argv):
            raise ValueError("invalid argv")
        stage = "initialize UTF-8 console"
        _configure_console()
        stage = "start shell"
        # Inherit the already redirected OS handles, not Python text wrappers.
        # The shell inherits this private console, never the caller's console.
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, shell=False)
        stage = "wait for shell"
        return proc.wait()
    except Exception as exc:
        # Neither argv nor exception text is safe to echo: both can contain the
        # user's command. A stage, type and OS error number suffice to diagnose.
        detail = f"{type(exc).__name__}, OS error {getattr(exc, 'winerror', None) or getattr(exc, 'errno', None)}"
        os.write(2, f"[shell bootstrap error] Cannot {stage} ({detail}).\n".encode())
        return 125


if __name__ == "__main__":
    code = main()
    if os.name == "nt":
        # SystemExit's C-int conversion cannot represent every Windows DWORD.
        exit_process = ctypes.WinDLL("kernel32").ExitProcess
        exit_process.argtypes = [ctypes.c_uint]
        exit_process.restype = None
        exit_process(code & 0xFFFFFFFF)
    sys.exit(code)
