"""
MCP server for safe tools: calculator, get_current_time, run_python.

These tools have no external side effects and are computationally bounded.
All implementations are self-contained (no dependency on core.tools).
"""

import ast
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

_CALC_MAX_EXPRESSION_CHARS = 1_000
_CALC_MAX_CONTAINER_ITEMS = 10_000
_CALC_MAX_RANGE_ITEMS = 100_000
_CALC_MAX_ABS_NUMBER = 1_000_000_000_000
_CALC_MAX_POWER_EXPONENT = 1_000

_CALC_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}

_CALC_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
    ast.Not: operator.not_,
}

_CALC_BOOL_OPS = {
    ast.And: all,
    ast.Or: any,
}

_CALC_COMPARE_OPS = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}

_CALC_MATH_BLOCKLIST = {"comb", "factorial", "fsum", "perm", "prod"}
_CALC_MATH_FUNCS = {
    name: value
    for name, value in vars(math).items()
    if callable(value) and not name.startswith("_") and name not in _CALC_MATH_BLOCKLIST
}
_CALC_MATH_CONSTANTS = {
    name: value
    for name, value in vars(math).items()
    if isinstance(value, (int, float)) and not name.startswith("_")
}


def _calc_check_number(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if abs(value) > _CALC_MAX_ABS_NUMBER:
            raise ValueError(f"numeric result exceeds limit ({_CALC_MAX_ABS_NUMBER:g})")
    return value


def _calc_check_container(value):
    if isinstance(value, (list, tuple, set)) and len(value) > _CALC_MAX_CONTAINER_ITEMS:
        raise ValueError(f"container exceeds limit ({_CALC_MAX_CONTAINER_ITEMS} items)")
    return value


def _calc_safe_range(*args):
    result = range(*args)
    if len(result) > _CALC_MAX_RANGE_ITEMS:
        raise ValueError(f"range exceeds limit ({_CALC_MAX_RANGE_ITEMS} items)")
    return result


def _calc_safe_sum(iterable, start=0):
    return _calc_check_number(sum(iterable, start))


def _calc_safe_pow(base, exp, mod=None):
    if isinstance(exp, (int, float)) and abs(exp) > _CALC_MAX_POWER_EXPONENT:
        raise ValueError(f"power exponent exceeds limit ({_CALC_MAX_POWER_EXPONENT})")
    if mod is None:
        return _calc_check_number(pow(base, exp))
    return _calc_check_number(pow(base, exp, mod))


_CALC_SAFE_FUNCS = {
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "sum": _calc_safe_sum,
    "pow": _calc_safe_pow,
    "int": int,
    "float": float,
    "str": str,
    "bool": bool,
    "len": len,
    "range": _calc_safe_range,
    "sorted": sorted,
    "list": list,
    "tuple": tuple,
    "set": set,
    "any": any,
    "all": all,
    "add": operator.add,
    "sub": operator.sub,
    "mul": operator.mul,
    "truediv": operator.truediv,
    "floordiv": operator.floordiv,
    "mod": operator.mod,
}


class _CalcSafeEval(ast.NodeVisitor):
    def visit_Expression(self, node):
        return self.visit(node.body)

    def visit_Constant(self, node):
        if isinstance(node.value, (int, float, str, bool, type(None))):
            return _calc_check_number(node.value)
        raise ValueError(f"unsupported constant: {node.value!r}")

    def visit_Name(self, node):
        if node.id in _CALC_MATH_CONSTANTS:
            return _CALC_MATH_CONSTANTS[node.id]
        raise ValueError(f"unknown name: {node.id}")

    def visit_Attribute(self, node):
        if isinstance(node.value, ast.Name) and node.value.id == "math":
            if node.attr in _CALC_MATH_CONSTANTS:
                return _CALC_MATH_CONSTANTS[node.attr]
        raise ValueError("only math constants can be read via attributes")

    def visit_BinOp(self, node):
        if isinstance(node.op, ast.Pow):
            return _calc_safe_pow(self.visit(node.left), self.visit(node.right))
        op = _CALC_BIN_OPS.get(type(node.op))
        if op is None:
            raise ValueError(f"unsupported operator: {type(node.op).__name__}")
        return _calc_check_number(op(self.visit(node.left), self.visit(node.right)))

    def visit_UnaryOp(self, node):
        op = _CALC_UNARY_OPS.get(type(node.op))
        if op is None:
            raise ValueError(f"unsupported unary operator: {type(node.op).__name__}")
        return _calc_check_number(op(self.visit(node.operand)))

    def visit_BoolOp(self, node):
        op = _CALC_BOOL_OPS.get(type(node.op))
        if op is None:
            raise ValueError(f"unsupported boolean operator: {type(node.op).__name__}")
        return op(bool(self.visit(value)) for value in node.values)

    def visit_Compare(self, node):
        left = self.visit(node.left)
        for op_node, comparator in zip(node.ops, node.comparators):
            op = _CALC_COMPARE_OPS.get(type(op_node))
            if op is None:
                raise ValueError(f"unsupported comparison: {type(op_node).__name__}")
            right = self.visit(comparator)
            if not op(left, right):
                return False
            left = right
        return True

    def visit_List(self, node):
        return _calc_check_container([self.visit(item) for item in node.elts])

    def visit_Tuple(self, node):
        return _calc_check_container(tuple(self.visit(item) for item in node.elts))

    def visit_Set(self, node):
        return _calc_check_container({self.visit(item) for item in node.elts})

    def visit_Call(self, node):
        if node.keywords:
            raise ValueError("keyword arguments are not supported")
        func = self._resolve_callable(node.func)
        args = [self.visit(arg) for arg in node.args]
        return _calc_check_container(_calc_check_number(func(*args)))

    def _resolve_callable(self, node):
        if isinstance(node, ast.Name) and node.id in _CALC_SAFE_FUNCS:
            return _CALC_SAFE_FUNCS[node.id]
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "math"
            and node.attr in _CALC_MATH_FUNCS
        ):
            return _CALC_MATH_FUNCS[node.attr]
        raise ValueError("unsupported function call")

    def generic_visit(self, node):
        raise ValueError(f"unsupported syntax: {type(node).__name__}")


@mcp.tool()
def calculate(expression: str) -> str:
    """Safely evaluate a mathematical expression over a restricted AST evaluator.

    Supports arithmetic (+, -, *, /, **, %), comparisons (>, <, ==),
    math module functions (sqrt, log, sin, cos, etc.), and builtins like
    sum/min/max/round. Returns the result as a string.
    """
    if len(expression) > _CALC_MAX_EXPRESSION_CHARS:
        return f"Error evaluating expression: expression exceeds {_CALC_MAX_EXPRESSION_CHARS} characters"
    try:
        tree = ast.parse(expression, mode="eval")
        result = _CalcSafeEval().visit(tree)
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
