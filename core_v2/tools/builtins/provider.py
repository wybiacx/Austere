from __future__ import annotations

from core_v2.tools.builtins.calculator import CALCULATOR_SCHEMA, calculator
from core_v2.tools.builtins.date_math import DATE_MATH_SCHEMA, date_math
from core_v2.tools.builtins.datetime_tool import CURRENT_TIME_SCHEMA, get_current_time
from core_v2.tools.builtins.hash_text import HASH_TEXT_SCHEMA, hash_text
from core_v2.tools.builtins.json_parse import JSON_PARSE_SCHEMA, json_parse
from core_v2.tools.builtins.regex_match import REGEX_MATCH_SCHEMA, regex_match
from core_v2.tools.builtins.text_count import TEXT_COUNT_SCHEMA, text_count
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
        name="text_count",
        description="Count characters, lines, words, and optional substring occurrences in text.",
        parameters=TEXT_COUNT_SCHEMA,
        func=text_count,
    )
    provider.register(
        name="regex_match",
        description="Run a bounded regular-expression search and return matches with spans and groups.",
        parameters=REGEX_MATCH_SCHEMA,
        func=regex_match,
    )
    provider.register(
        name="json_parse",
        description="Validate JSON, pretty-print it, and optionally extract a value by dotted path.",
        parameters=JSON_PARSE_SCHEMA,
        func=json_parse,
    )
    provider.register(
        name="date_math",
        description="Perform ISO date calculations: add days, compute day differences, or get weekday.",
        parameters=DATE_MATH_SCHEMA,
        func=date_math,
    )
    provider.register(
        name="hash_text",
        description="Hash text with sha256, sha1, md5, or blake2b and return the hex digest.",
        parameters=HASH_TEXT_SCHEMA,
        func=hash_text,
    )
    return provider
