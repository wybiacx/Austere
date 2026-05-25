from __future__ import annotations

from core_v2.tools.builtins.calculator import CALCULATOR_SCHEMA, calculator
from core_v2.tools.builtins.datetime_tool import CURRENT_TIME_SCHEMA, get_current_time
from core_v2.tools.builtins.python_exec import RUN_PYTHON_SCHEMA, run_python
from core_v2.tools.providers import RiskLevel
from core_v2.tools.providers.local import LocalToolProvider


def build_local_provider() -> LocalToolProvider:
    provider = LocalToolProvider()
    provider.register(
        name="calculator",
        description=(
            "Safely evaluate a mathematical expression. Supports arithmetic, "
            "comparisons, math module functions, and simple builtins."
        ),
        parameters=CALCULATOR_SCHEMA,
        func=calculator,
    )
    provider.register(
        name="get_current_time",
        description="Get the current UTC date and time. Optionally accepts a strftime format string.",
        parameters=CURRENT_TIME_SCHEMA,
        func=get_current_time,
    )
    provider.register(
        name="run_python",
        description=(
            "Execute a Python code snippet and capture stdout/stderr. "
            "Use print() to output results."
        ),
        parameters=RUN_PYTHON_SCHEMA,
        func=run_python,
        risk=RiskLevel.RUNS_CODE,
    )
    return provider
