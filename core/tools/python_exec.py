import sys
from io import StringIO


def run_python(code: str) -> str:
    """Execute a short Python snippet and return stdout + stderr."""
    _stdout, _stderr = StringIO(), StringIO()
    try:
        sys.stdout = _stdout
        sys.stderr = _stderr
        exec(code, {"__builtins__": __builtins__}, {})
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
