"""
MCP server for safe tools: calculator, get_current_time, web_search, run_python.

These tools avoid filesystem/shell side effects and are computationally bounded
except web_search, which performs a read-only Tavily API request.
All implementations are self-contained (no dependency on core.tools).
"""

import ast
import hashlib
import json
import math
import multiprocessing
import operator
import os
import re
import resource
import signal
import sys
from datetime import UTC, datetime, timedelta
from datetime import date as date_cls
from io import StringIO

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("safe-tools", log_level="WARNING")

_MAX_TEXT_CHARS = 100_000
_MAX_SEARCH_QUERY_CHARS = 500
_MAX_SEARCH_RESULTS = 10


def _json_result(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)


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
    name: value for name, value in vars(math).items() if isinstance(value, (int, float)) and not name.startswith("_")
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
    now = datetime.now(tz=UTC)
    return now.strftime(format)


# ── web_search ────────────────────────────────────────────────────────────────────


def _get_tavily_client():
    api_key = os.getenv("TAVILY_API_KEY")
    if not api_key:
        raise RuntimeError("TAVILY_API_KEY not found in environment")

    try:
        from tavily import TavilyClient
    except Exception as exc:
        raise RuntimeError(f"failed to import TavilyClient: {exc}") from exc

    return TavilyClient(api_key)


@mcp.tool()
def web_search(
    query: str,
    max_results: int = 5,
    include_answer: str = "basic",
    search_depth: str = "advanced",
) -> str:
    """Search the web using Tavily and return structured results.

    Args:
        query: Search query string. Limited to 500 characters.
        max_results: Maximum result count, clamped to 1..10.
        include_answer: Tavily answer mode: "basic" or "advanced".
        search_depth: Tavily search depth: "basic" or "advanced".
    """
    query = query.strip()
    if not query:
        return "Error: query is required"
    if len(query) > _MAX_SEARCH_QUERY_CHARS:
        return f"Error: query exceeds {_MAX_SEARCH_QUERY_CHARS} characters"
    if include_answer not in {"basic", "advanced"}:
        return "Error: include_answer must be one of basic, advanced"
    if search_depth not in {"basic", "advanced"}:
        return "Error: search_depth must be one of basic, advanced"

    max_results = max(1, min(max_results, _MAX_SEARCH_RESULTS))

    try:
        client = _get_tavily_client()
        response = client.search(
            query=query,
            max_results=max_results,
            include_answer=include_answer,
            search_depth=search_depth,
        )
    except Exception as exc:
        return f"Error: web search failed: {exc}"

    parts: list[str] = []

    answer = response.get("answer")
    if answer:
        parts.append(f"[Answer]\n{answer}")

    results = response.get("results", [])
    if results:
        lines = []
        for i, result in enumerate(results, 1):
            title = result.get("title", "(no title)")
            url = result.get("url", "")
            content = result.get("content", "")
            lines.append(f"{i}. {title}\n   URL: {url}\n   {content}")
        parts.append("[Results]\n" + "\n".join(lines))

    if parts:
        return "\n\n".join(parts)
    return _json_result(response)


# ── text utilities ────────────────────────────────────────────────────────────────


@mcp.tool()
def text_count(text: str, substring: str = "") -> str:
    """Count text length, lines, words, characters, and optional substring occurrences.

    Args:
        text: Input text to inspect. Limited to 100,000 characters.
        substring: Optional literal substring to count inside text.
    """
    if len(text) > _MAX_TEXT_CHARS:
        return f"Error: text exceeds {_MAX_TEXT_CHARS} characters"

    lines = text.splitlines()
    result = {
        "characters": len(text),
        "characters_no_whitespace": sum(1 for ch in text if not ch.isspace()),
        "lines": len(lines),
        "non_empty_lines": sum(1 for line in lines if line.strip()),
        "words": len(re.findall(r"\S+", text)),
    }
    if substring:
        result["substring"] = substring
        result["substring_occurrences"] = text.count(substring)
    return _json_result(result)


_MAX_REGEX_PATTERN_CHARS = 500
_MAX_REGEX_TEXT_CHARS = 20_000
_MAX_REGEX_MATCHES = 50
_REGEX_TIMEOUT_SEC = 2
_RISKY_REGEX_RE = re.compile(r"\((?:[^()\\]|\\.)*[+*](?:[^()\\]|\\.)*\)\s*(?:[+*]|\{\d*,?\d*\})")


def _regex_worker(pattern: str, text: str, flags: int, max_matches: int, result_queue) -> None:
    try:
        compiled = re.compile(pattern, flags)
        matches = []
        for match in compiled.finditer(text):
            matches.append(
                {
                    "span": [match.start(), match.end()],
                    "match": match.group(0),
                    "groups": list(match.groups()),
                    "groupdict": match.groupdict(),
                }
            )
            if len(matches) >= max_matches:
                break
        result_queue.put(
            (
                "ok",
                {
                    "matched": bool(matches),
                    "match_count_returned": len(matches),
                    "truncated": len(matches) >= max_matches,
                    "matches": matches,
                },
            )
        )
    except Exception as exc:
        result_queue.put(("error", str(exc)))


@mcp.tool()
def regex_match(pattern: str, text: str, ignore_case: bool = False, max_matches: int = 20) -> str:
    """Run a bounded regular-expression search and return matches.

    Args:
        pattern: Python regular expression. Limited to 500 characters.
        text: Text to search. Limited to 20,000 characters.
        ignore_case: Whether to use case-insensitive matching.
        max_matches: Maximum matches to return, capped at 50.
    """
    if len(pattern) > _MAX_REGEX_PATTERN_CHARS:
        return f"Error: pattern exceeds {_MAX_REGEX_PATTERN_CHARS} characters"
    if len(text) > _MAX_REGEX_TEXT_CHARS:
        return f"Error: text exceeds {_MAX_REGEX_TEXT_CHARS} characters"
    if _RISKY_REGEX_RE.search(pattern):
        return "Error: pattern rejected because it contains nested quantifiers"

    max_matches = max(1, min(max_matches, _MAX_REGEX_MATCHES))
    flags = re.IGNORECASE if ignore_case else 0
    ctx = multiprocessing.get_context("spawn")
    result_queue = ctx.Queue()
    process = ctx.Process(
        target=_regex_worker,
        args=(pattern, text, flags, max_matches, result_queue),
        daemon=True,
    )
    process.start()
    process.join(timeout=_REGEX_TIMEOUT_SEC)

    if process.is_alive():
        process.terminate()
        process.join(timeout=1)
        return f"Error: regex timed out ({_REGEX_TIMEOUT_SEC}s limit)"

    if not result_queue.empty():
        status, payload = result_queue.get()
        if status == "error":
            return f"Error: {payload}"
        return _json_result(payload)

    return "Error: regex subprocess failed unexpectedly"


_MAX_JSON_CHARS = 100_000


def _json_path_get(value, path: str):
    current = value
    if not path:
        return current
    for part in path.split("."):
        if isinstance(current, list):
            if not part.isdigit():
                raise KeyError(f"list index must be numeric: {part}")
            index = int(part)
            current = current[index]
        elif isinstance(current, dict):
            current = current[part]
        else:
            raise KeyError(f"cannot descend into {type(current).__name__}")
    return current


@mcp.tool()
def json_parse(text: str, path: str = "") -> str:
    """Validate JSON, pretty-print it, and optionally extract a dotted path.

    Args:
        text: JSON text. Limited to 100,000 characters.
        path: Optional dotted path, e.g. "items.0.name".
    """
    if len(text) > _MAX_JSON_CHARS:
        return f"Error: JSON text exceeds {_MAX_JSON_CHARS} characters"
    try:
        parsed = json.loads(text)
        selected = _json_path_get(parsed, path)
    except Exception as exc:
        return f"Error: {exc}"
    return _json_result(
        {
            "valid": True,
            "type": type(parsed).__name__,
            "path": path,
            "value": selected,
            "pretty": json.dumps(parsed, ensure_ascii=False, indent=2, sort_keys=True),
        }
    )


def _parse_iso_date(value: str) -> date_cls:
    try:
        return date_cls.fromisoformat(value)
    except ValueError:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()


@mcp.tool()
def date_math(operation: str, date_value: str, days: int = 0, other_date: str = "") -> str:
    """Perform bounded ISO date calculations.

    Args:
        operation: One of add_days, diff_days, weekday.
        date_value: ISO date or datetime, e.g. 2026-05-16.
        days: Days to add for add_days; absolute value limited to 100,000.
        other_date: Second ISO date/datetime for diff_days.
    """
    if abs(days) > 100_000:
        return "Error: days exceeds 100000"
    try:
        first = _parse_iso_date(date_value)
        if operation == "add_days":
            result_date = first + timedelta(days=days)
            return _json_result(
                {
                    "operation": operation,
                    "input": first.isoformat(),
                    "days": days,
                    "result": result_date.isoformat(),
                    "weekday": result_date.strftime("%A"),
                }
            )
        if operation == "diff_days":
            if not other_date:
                return "Error: other_date is required for diff_days"
            second = _parse_iso_date(other_date)
            return _json_result(
                {
                    "operation": operation,
                    "date_value": first.isoformat(),
                    "other_date": second.isoformat(),
                    "days": (second - first).days,
                }
            )
        if operation == "weekday":
            return _json_result(
                {
                    "operation": operation,
                    "date": first.isoformat(),
                    "weekday": first.strftime("%A"),
                    "iso_weekday": first.isoweekday(),
                }
            )
        return "Error: operation must be one of add_days, diff_days, weekday"
    except Exception as exc:
        return f"Error: {exc}"


@mcp.tool()
def hash_text(text: str, algorithm: str = "sha256") -> str:
    """Hash text with sha256, sha1, md5, or blake2b.

    Args:
        text: Input text. Limited to 100,000 characters.
        algorithm: Hash algorithm: sha256, sha1, md5, or blake2b.
    """
    if len(text) > _MAX_TEXT_CHARS:
        return f"Error: text exceeds {_MAX_TEXT_CHARS} characters"
    algorithms = {
        "sha256": hashlib.sha256,
        "sha1": hashlib.sha1,
        "md5": hashlib.md5,
        "blake2b": hashlib.blake2b,
    }
    if algorithm not in algorithms:
        return "Error: algorithm must be one of sha256, sha1, md5, blake2b"
    digest = algorithms[algorithm](text.encode("utf-8")).hexdigest()
    return _json_result(
        {
            "algorithm": algorithm,
            "bytes": len(text.encode("utf-8")),
            "hex": digest,
        }
    )


# ── run_python ─────────────────────────────────────────────────────────────────────

_ALLOWED_MODULES = frozenset(
    {
        "math",
        "json",
        "datetime",
        "collections",
        "itertools",
        "functools",
        "statistics",
        "decimal",
        "fractions",
        "random",
        "re",
        "string",
        "textwrap",
        "unicodedata",
        "base64",
        "hashlib",
        "hmac",
        "copy",
        "pprint",
        "csv",
        "io",
        "numpy",
        "pandas",
    }
)


def _safe_import(name, *args, **kwargs):
    if name not in _ALLOWED_MODULES:
        top_level = name.split(".")[0]
        if top_level not in _ALLOWED_MODULES:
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
