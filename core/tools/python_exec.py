import sys
import math
import json
import datetime
from io import StringIO


_ALLOWED_MODULES = frozenset({
    "math", "json", "datetime", "collections", "itertools", "functools",
    "statistics", "decimal", "fractions", "random",
    "re", "string", "textwrap", "unicodedata",
    "base64", "hashlib", "hmac",
    "copy", "pprint",
    "csv", "io",
})


def _safe_import(name, *args, **kwargs):
    if name not in _ALLOWED_MODULES:
        raise ImportError(f"import of '{name}' is not allowed")
    return __import__(name, *args, **kwargs)


_SAFE_BUILTINS = {
    "abs": abs,
    "all": all,
    "any": any,
    "bool": bool,
    "bytes": bytes,
    "callable": callable,
    "chr": chr,
    "complex": complex,
    "dict": dict,
    "divmod": divmod,
    "enumerate": enumerate,
    "filter": filter,
    "float": float,
    "format": format,
    "frozenset": frozenset,
    "hash": hash,
    "hex": hex,
    "int": int,
    "isinstance": isinstance,
    "issubclass": issubclass,
    "iter": iter,
    "len": len,
    "list": list,
    "map": map,
    "max": max,
    "min": min,
    "next": next,
    "oct": oct,
    "ord": ord,
    "pow": pow,
    "print": print,
    "range": range,
    "repr": repr,
    "reversed": reversed,
    "round": round,
    "set": set,
    "slice": slice,
    "sorted": sorted,
    "str": str,
    "sum": sum,
    "tuple": tuple,
    "type": type,
    "zip": zip,
    "__import__": _safe_import,
}

_SAFE_LOCALS = {
    "math": math,
    "json": json,
    "datetime": datetime,
}


def run_python(code: str) -> str:
    """Execute a short Python snippet and return stdout + stderr."""
    _stdout, _stderr = StringIO(), StringIO()
    sandbox_globals = {"__builtins__": _SAFE_BUILTINS, **_SAFE_LOCALS}
    try:
        sys.stdout = _stdout
        sys.stderr = _stderr
        exec(code, sandbox_globals, {})
    except Exception as e:
        return f"Error: {e}"
    finally:
        sys.stdout = sys.__stdout__
        sys.stderr = sys.__stderr__

    out = _stdout.getvalue()
    err = _stderr.getvalue()
    parts = []
    if out:
        parts.append(out.rstrip())
    if err:
        parts.append(f"[stderr]\n{err.rstrip()}")
    return "\n".join(parts) if parts else "(no output)"


RUN_PYTHON_SCHEMA = {
    "type": "object",
    "properties": {
        "code": {
            "type": "string",
            "description": "Python code snippet to execute. Captures stdout and stderr. Use print() to return results.",
        },
    },
    "required": ["code"],
}
