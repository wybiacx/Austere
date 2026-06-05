from __future__ import annotations

from austere.core.tools.builtins._tools import (
    CALCULATOR_SCHEMA,
    DATE_MATH_SCHEMA,
    HASH_TEXT_SCHEMA,
    JSON_PARSE_SCHEMA,
    REGEX_MATCH_SCHEMA,
    TEXT_COUNT_SCHEMA,
    calculator,
    date_math,
    hash_text,
    json_parse,
    regex_match,
    text_count,
)
from austere.core.tools.builtins.datetime_tool import CURRENT_TIME_SCHEMA, get_current_time
from austere.core.tools.providers.local import LocalToolProvider


def build_local_provider(*, provider_name: str = "local") -> LocalToolProvider:
    provider = LocalToolProvider(provider_name=provider_name)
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
