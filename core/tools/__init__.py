from core.tools.base import ToolRegistry
from core.tools.bash_tool import RUN_BASH_SCHEMA, run_bash
from core.tools.calculator import CALCULATOR_SCHEMA, calculator
from core.tools.datetime_tool import CURRENT_TIME_SCHEMA, get_current_time
from core.tools.file_ops import READ_FILE_SCHEMA, WRITE_FILE_SCHEMA, read_file, write_file
from core.tools.python_exec import RUN_PYTHON_SCHEMA, run_python
from core.tools.web_search import WEB_SEARCH_SCHEMA, web_search


def create_default_registry() -> ToolRegistry:
    """Create a ToolRegistry pre-loaded with all built-in tools."""
    registry = ToolRegistry()

    registry.register(
        name="calculator",
        description="Safely evaluate a mathematical expression. Supports arithmetic, comparisons, math module functions (sqrt, log, sin, etc.), and builtins like sum/min/max/round.",
        parameters=CALCULATOR_SCHEMA,
        func=calculator,
    )

    registry.register(
        name="get_current_time",
        description="Get the current UTC date and time. Optionally accepts a strftime format string.",
        parameters=CURRENT_TIME_SCHEMA,
        func=get_current_time,
    )

    # registry.register(
    #     name="read_file",
    #     description="Read the contents of a file from the filesystem. Returns the file content as a string.",
    #     parameters=READ_FILE_SCHEMA,
    #     func=read_file,
    # )

    # registry.register(
    #     name="write_file",
    #     description="Write content to a file on the filesystem. Creates parent directories if they don't exist.",
    #     parameters=WRITE_FILE_SCHEMA,
    #     func=write_file,
    #     requires_approval=True,
    # )

    registry.register(
        name="run_python",
        description="Execute a Python code snippet and capture stdout/stderr. Use print() to output results. Useful for data analysis, calculations, and quick scripts.",
        parameters=RUN_PYTHON_SCHEMA,
        func=run_python,
    )

    # registry.register(
    #     name="web_search",
    #     description="Search the web for current information. Placeholder — requires a search API backend to be configured.",
    #     parameters=WEB_SEARCH_SCHEMA,
    #     func=web_search,
    # )

    # registry.register(
    #     name="run_bash",
    #     description="Execute a shell command in a temporary directory. Captures stdout, stderr, and exit code. Includes safety checks against destructive commands.",
    #     parameters=RUN_BASH_SCHEMA,
    #     func=run_bash,
    #     requires_approval=True,
    # )

    return registry
