import ast
import math
import operator

_MAX_EXPRESSION_CHARS = 1_000
_MAX_CONTAINER_ITEMS = 10_000
_MAX_RANGE_ITEMS = 100_000
_MAX_STRING_CHARS = 100_000
_MAX_ABS_NUMBER = 1_000_000_000_000
_MAX_POWER_EXPONENT = 1_000

_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}

_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
    ast.Not: operator.not_,
}

_BOOL_OPS = {
    ast.And: all,
    ast.Or: any,
}

_COMPARE_OPS = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}

_MATH_BLOCKLIST = {"comb", "factorial", "fsum", "perm", "prod"}
_MATH_FUNCS = {
    name: value
    for name, value in vars(math).items()
    if callable(value) and not name.startswith("_") and name not in _MATH_BLOCKLIST
}
_MATH_CONSTANTS = {
    name: value for name, value in vars(math).items() if isinstance(value, (int, float)) and not name.startswith("_")
}


def _check_number(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if abs(value) > _MAX_ABS_NUMBER:
            raise ValueError(f"numeric result exceeds limit ({_MAX_ABS_NUMBER:g})")
    return value


def _check_string(value):
    if isinstance(value, str) and len(value) > _MAX_STRING_CHARS:
        raise ValueError(f"string result exceeds limit ({_MAX_STRING_CHARS} characters)")
    return value


def _check_container(value):
    if isinstance(value, (list, tuple, set)) and len(value) > _MAX_CONTAINER_ITEMS:
        raise ValueError(f"container exceeds limit ({_MAX_CONTAINER_ITEMS} items)")
    return value


def _check_value(value):
    return _check_container(_check_string(_check_number(value)))


def _safe_mul(left, right):
    if isinstance(left, (str, list, tuple)) and isinstance(right, int):
        result_len = len(left) * max(right, 0)
        limit = _MAX_STRING_CHARS if isinstance(left, str) else _MAX_CONTAINER_ITEMS
        if result_len > limit:
            raise ValueError(f"multiplication result exceeds limit ({limit} items)")
    if isinstance(right, (str, list, tuple)) and isinstance(left, int):
        result_len = len(right) * max(left, 0)
        limit = _MAX_STRING_CHARS if isinstance(right, str) else _MAX_CONTAINER_ITEMS
        if result_len > limit:
            raise ValueError(f"multiplication result exceeds limit ({limit} items)")
    return _check_value(operator.mul(left, right))


def _safe_range(*args):
    result = range(*args)
    if len(result) > _MAX_RANGE_ITEMS:
        raise ValueError(f"range exceeds limit ({_MAX_RANGE_ITEMS} items)")
    return result


def _safe_sum(iterable, start=0):
    return _check_value(sum(iterable, start))


def _safe_pow(base, exp, mod=None):
    if isinstance(exp, (int, float)) and abs(exp) > _MAX_POWER_EXPONENT:
        raise ValueError(f"power exponent exceeds limit ({_MAX_POWER_EXPONENT})")
    if mod is None:
        return _check_value(pow(base, exp))
    return _check_value(pow(base, exp, mod))


_SAFE_FUNCS = {
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "sum": _safe_sum,
    "pow": _safe_pow,
    "int": int,
    "float": float,
    "str": str,
    "bool": bool,
    "len": len,
    "range": _safe_range,
    "sorted": sorted,
    "list": list,
    "tuple": tuple,
    "set": set,
    "any": any,
    "all": all,
    "add": operator.add,
    "sub": operator.sub,
    "mul": _safe_mul,
    "truediv": operator.truediv,
    "floordiv": operator.floordiv,
    "mod": operator.mod,
}


class _SafeEval(ast.NodeVisitor):
    def visit_Expression(self, node):
        return self.visit(node.body)

    def visit_Constant(self, node):
        if isinstance(node.value, (int, float, str, bool, type(None))):
            return _check_value(node.value)
        raise ValueError(f"unsupported constant: {node.value!r}")

    def visit_Name(self, node):
        if node.id in _MATH_CONSTANTS:
            return _MATH_CONSTANTS[node.id]
        raise ValueError(f"unknown name: {node.id}")

    def visit_Attribute(self, node):
        if isinstance(node.value, ast.Name) and node.value.id == "math":
            if node.attr in _MATH_CONSTANTS:
                return _MATH_CONSTANTS[node.attr]
        raise ValueError("only math constants can be read via attributes")

    def visit_BinOp(self, node):
        if isinstance(node.op, ast.Mult):
            return _safe_mul(self.visit(node.left), self.visit(node.right))
        if isinstance(node.op, ast.Pow):
            return _safe_pow(self.visit(node.left), self.visit(node.right))
        op = _BIN_OPS.get(type(node.op))
        if op is None:
            raise ValueError(f"unsupported operator: {type(node.op).__name__}")
        return _check_value(op(self.visit(node.left), self.visit(node.right)))

    def visit_UnaryOp(self, node):
        op = _UNARY_OPS.get(type(node.op))
        if op is None:
            raise ValueError(f"unsupported unary operator: {type(node.op).__name__}")
        return _check_value(op(self.visit(node.operand)))

    def visit_BoolOp(self, node):
        op = _BOOL_OPS.get(type(node.op))
        if op is None:
            raise ValueError(f"unsupported boolean operator: {type(node.op).__name__}")
        return op(bool(self.visit(value)) for value in node.values)

    def visit_Compare(self, node):
        left = self.visit(node.left)
        for op_node, comparator in zip(node.ops, node.comparators, strict=False):
            op = _COMPARE_OPS.get(type(op_node))
            if op is None:
                raise ValueError(f"unsupported comparison: {type(op_node).__name__}")
            right = self.visit(comparator)
            if not op(left, right):
                return False
            left = right
        return True

    def visit_List(self, node):
        return _check_container([self.visit(item) for item in node.elts])

    def visit_Tuple(self, node):
        return _check_container(tuple(self.visit(item) for item in node.elts))

    def visit_Set(self, node):
        return _check_container({self.visit(item) for item in node.elts})

    def visit_Call(self, node):
        if node.keywords:
            raise ValueError("keyword arguments are not supported")
        func = self._resolve_callable(node.func)
        args = [self.visit(arg) for arg in node.args]
        return _check_value(func(*args))

    def _resolve_callable(self, node):
        if isinstance(node, ast.Name) and node.id in _SAFE_FUNCS:
            return _SAFE_FUNCS[node.id]
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "math"
            and node.attr in _MATH_FUNCS
        ):
            return _MATH_FUNCS[node.attr]
        raise ValueError("unsupported function call")

    def generic_visit(self, node):
        raise ValueError(f"unsupported syntax: {type(node).__name__}")


def calculator(expression: str) -> str:
    """Safely evaluate a mathematical expression and return the result."""
    if len(expression) > _MAX_EXPRESSION_CHARS:
        return f"Error evaluating expression: expression exceeds {_MAX_EXPRESSION_CHARS} characters"
    try:
        tree = ast.parse(expression, mode="eval")
        result = _SafeEval().visit(tree)
        return str(result)
    except Exception as e:
        return f"Error evaluating expression: {e}"


CALCULATOR_SCHEMA = {
    "type": "object",
    "properties": {
        "expression": {
            "type": "string",
            "description": (
                "A mathematical expression to evaluate, "
                "e.g. '2 + 3 * 4' or 'math.sqrt(16)'. "
                "Supports arithmetic, comparisons, and math module functions."
            ),
        },
    },
    "required": ["expression"],
}
