"""Small Python-script commands for real API/Host execution tests."""

from __future__ import annotations

import os
import shlex
import sys
from pathlib import Path

from austere.core.tools.implementations.shell.provider import execution_tool_name

EXECUTION_TOOL_NAME = execution_tool_name()


def python_command(script: str | Path, *, executable: str | None = None, backend: str | None = None) -> str:
    executable = executable or sys.executable
    if backend is None:
        if os.name == "nt":
            from austere.core.tools.implementations.shell.windows import _select_backend

            backend = _select_backend("auto")
        else:
            backend = "posix"
    argv = [executable, str(script)]
    if backend == "posix":
        return shlex.join(argv)
    if backend == "powershell":
        return "& " + " ".join("'" + arg.replace("'", "''") + "'" for arg in argv)
    if backend == "cmd":
        return " ".join('"' + arg + '"' for arg in argv)
    raise ValueError(f"unknown test shell backend: {backend}")


def python_arguments(script: Path, source: str, *, background: bool = False) -> dict:
    script.write_text(source, encoding="utf-8")
    arguments = {"command": python_command(script), "prefix": "python", "explanation": "run test script"}
    if background:
        arguments["run_in_background"] = True
    return arguments
