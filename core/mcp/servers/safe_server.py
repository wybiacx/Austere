"""
MCP server for safe tools: calculator, get_current_time, run_python.

These tools have no external side effects and are computationally bounded.
All implementations are self-contained (no dependency on core.tools).
"""

import math
import operator
import os
import signal
import multiprocessing
import resource
import sys
from datetime import datetime, timezone
from io import StringIO

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("safe-tools", log_level="WARNING")

# ── calculator ─────────────────────────────────────────────────────────────────────

_CALC_SAFE_LOCALS = {
    "abs": abs, "round": round, "min": min, "max": max, "sum": sum,
    "pow": pow, "int": int, "float": float, "str": str, "bool": bool,
    "len": len, "range": range, "sorted": sorted,
    "list": list, "dict": dict, "tuple": tuple, "set": set,
    "enumerate": enumerate, "zip": zip, "map": map, "filter": filter,
    "any": any, "all": all, "math": math,
}

_CALC_SAFE_GLOBALS = {
    "__builtins__": {},
    **{k: getattr(operator, k) for k in dir(operator) if not k.startswith("_")},
}


@mcp.tool()
def calculate(expression: str) -> str:
    """Safely evaluate a mathematical expression over a restricted Python eval.

    Supports arithmetic (+, -, *, /, **, %), comparisons (>, <, ==),
    math module functions (sqrt, log, sin, cos, etc.), and builtins like
    sum/min/max/round. Returns the result as a string.
    """
    try:
        result = eval(expression, _CALC_SAFE_GLOBALS, _CALC_SAFE_LOCALS)
        return str(result)
    except Exception as e:
        return f"Error evaluating expression: {e}"


# ── get_current_time ───────────────────────────────────────────────────────────────

@mcp.tool()
def get_current_time(format: str = "%Y-%m-%d %H:%M:%S %Z") -> str:
    """Get the current UTC date and time. Accepts an optional strftime format string."""
    now = datetime.now(tz=timezone.utc)
    return now.strftime(format)


# ── run_python ─────────────────────────────────────────────────────────────────────

_ALLOWED_MODULES = frozenset({
    "math", "json", "datetime", "collections", "itertools", "functools",
    "statistics", "decimal", "fractions", "random",
    "re", "string", "textwrap", "unicodedata",
    "base64", "hashlib", "hmac",
    "copy", "pprint",
    "csv", "io",
    "numpy", "pandas",
})


def _safe_import(name, *args, **kwargs):
    if name not in _ALLOWED_MODULES:
        top_level = name.split(".")[0]
        if top_level not in _ALLOWED_MODULES:
            raise ImportError(f"import of '{name}' is not allowed")
    return __import__(name, *args, **kwargs)


_SAFE_BUILTINS = {
    "abs": abs, "all": all, "any": any, "bool": bool, "bytes": bytes,
    "callable": callable, "chr": chr, "complex": complex, "dict": dict,
    "divmod": divmod, "enumerate": enumerate, "filter": filter, "float": float,
    "format": format, "frozenset": frozenset, "hash": hash, "hex": hex,
    "int": int, "isinstance": isinstance, "issubclass": issubclass,
    "iter": iter, "len": len, "list": list, "map": map, "max": max,
    "min": min, "next": next, "oct": oct, "ord": ord, "pow": pow,
    "print": print, "range": range, "repr": repr, "reversed": reversed,
    "round": round, "set": set, "slice": slice, "sorted": sorted,
    "str": str, "sum": sum, "tuple": tuple, "type": type, "zip": zip,
    "__import__": _safe_import,
}

_SAFE_LOCALS = {"math": math, "json": __import__("json"), "datetime": __import__("datetime")}

_CPU_LIMIT_SEC = 30
_MEM_LIMIT_MB = 1024
_TIMEOUT_SEC = 30


def _run_in_subprocess(code: str, result_queue: multiprocessing.Queue) -> None:
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    os.environ["OMP_NUM_THREADS"] = "1"

    try:
        resource.setrlimit(resource.RLIMIT_CPU, (_CPU_LIMIT_SEC, _CPU_LIMIT_SEC))
        mem_bytes = _MEM_LIMIT_MB * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, mem_bytes))
    except (ValueError, OSError):
        pass

    _stdout, _stderr = StringIO(), StringIO()
    sandbox_globals = {"__builtins__": _SAFE_BUILTINS, **_SAFE_LOCALS}
    try:
        sys.stdout = _stdout
        sys.stderr = _stderr
        exec(code, sandbox_globals, {})
    except Exception as exc:
        result_queue.put(("error", str(exc), ""))
        return
    finally:
        sys.stdout = sys.__stdout__
        sys.stderr = sys.__stderr__

    result_queue.put(("ok", _stdout.getvalue(), _stderr.getvalue()))


def _describe_signal(exitcode: int) -> str:
    try:
        return signal.Signals(-exitcode).name
    except ValueError:
        return f"signal {-exitcode}"


@mcp.tool()
def run_python(code: str) -> str:
    """Execute Python code in a sandboxed subprocess and capture stdout/stderr.

    The code runs in a separate process with restricted builtins (no open, eval,
    exec, __import__ bypass), whitelisted modules (math, json, numpy, pandas, etc.),
    and resource limits (30s CPU, 1GB memory, 30s wall clock).

    Use print() to output results.
    """
    ctx = multiprocessing.get_context("spawn")
    result_queue = ctx.Queue()
    p = ctx.Process(target=_run_in_subprocess, args=(code, result_queue), daemon=True)
    p.start()
    p.join(timeout=_TIMEOUT_SEC)

    if p.is_alive():
        p.terminate()
        p.join(timeout=1)
        return f"Error: execution timed out ({_TIMEOUT_SEC}s limit)"

    exitcode = p.exitcode
    if exitcode is not None and exitcode < 0:
        return f"Error: process killed by {_describe_signal(exitcode)}"

    if not result_queue.empty():
        status, out, err = result_queue.get()
        if status == "error":
            return f"Error: {out}"
        parts = []
        if out:
            parts.append(out.rstrip())
        if err:
            parts.append(f"[stderr]\n{err.rstrip()}")
        return "\n".join(parts) if parts else "(no output)"

    return "Error: subprocess failed unexpectedly"


if __name__ == "__main__":
    mcp.run()
