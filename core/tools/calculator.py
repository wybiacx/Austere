import math
import operator
from typing import Any


_SAFE_LOCALS = {
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "sum": sum,
    "pow": pow,
    "int": int,
    "float": float,
    "str": str,
    "bool": bool,
    "len": len,
    "range": range,
    "sorted": sorted,
    "list": list,
    "dict": dict,
    "tuple": tuple,
    "set": set,
    "enumerate": enumerate,
    "zip": zip,
    "map": map,
    "filter": filter,
    "any": any,
    "all": all,
    "math": math,
}

_SAFE_GLOBALS = {
    "__builtins__": {},
    **{k: getattr(operator, k) for k in dir(operator) if not k.startswith("_")},
}


def calculator(expression: str) -> str:
    """Safely evaluate a mathematical expression and return the result."""
    try:
        result = eval(expression, _SAFE_GLOBALS, _SAFE_LOCALS)
        return str(result)
    except Exception as e:
        return f"Error evaluating expression: {e}"


CALCULATOR_SCHEMA = {
    "type": "object",
    "properties": {
        "expression": {
            "type": "string",
            "description": "A mathematical expression to evaluate, e.g. '2 + 3 * 4' or 'math.sqrt(16)'. Supports arithmetic, comparisons, and math module functions.",
        },
    },
    "required": ["expression"],
}
