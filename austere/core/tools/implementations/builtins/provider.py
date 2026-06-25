from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import Any

from austere.core.tools.contracts.provider import ToolCategory
from austere.core.tools.implementations.builtins._tools import (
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
from austere.core.tools.implementations.builtins.datetime_tool import CURRENT_TIME_SCHEMA, get_current_time
from austere.core.tools.providers.local import LocalToolProvider


@dataclass(frozen=True)
class _BuiltinToolRegistration:
    name: str
    description: str
    parameters: dict[str, Any]
    func: Callable[..., object]


_BUILTIN_TOOL_REGISTRY: tuple[_BuiltinToolRegistration, ...] = (
    _BuiltinToolRegistration(
        name="calculator",
        description=(
            "Safely evaluate a mathematical expression. Supports arithmetic, "
            "comparisons, math module functions, and simple builtins."
        ),
        parameters=CALCULATOR_SCHEMA,
        func=calculator,
    ),
    _BuiltinToolRegistration(
        name="get_current_time",
        description="Get the current UTC date and time. Optionally accepts a strftime format string.",
        parameters=CURRENT_TIME_SCHEMA,
        func=get_current_time,
    ),
    _BuiltinToolRegistration(
        name="text_count",
        description="Count characters, lines, words, and optional substring occurrences in text.",
        parameters=TEXT_COUNT_SCHEMA,
        func=text_count,
    ),
    _BuiltinToolRegistration(
        name="regex_match",
        description="Run a bounded regular-expression search and return matches with spans and groups.",
        parameters=REGEX_MATCH_SCHEMA,
        func=regex_match,
    ),
    _BuiltinToolRegistration(
        name="json_parse",
        description="Validate JSON, pretty-print it, and optionally extract a value by dotted path.",
        parameters=JSON_PARSE_SCHEMA,
        func=json_parse,
    ),
    _BuiltinToolRegistration(
        name="date_math",
        description="Perform ISO date calculations: add days, compute day differences, or get weekday.",
        parameters=DATE_MATH_SCHEMA,
        func=date_math,
    ),
    _BuiltinToolRegistration(
        name="hash_text",
        description="Hash text with sha256, sha1, md5, or blake2b and return the hex digest.",
        parameters=HASH_TEXT_SCHEMA,
        func=hash_text,
    ),
)

ALL_BUILTIN_TOOL_NAMES = frozenset(registration.name for registration in _BUILTIN_TOOL_REGISTRY)


def build_local_provider(
    *,
    provider_name: str = "local",
    enabled_tools: Collection[str] = (),
) -> LocalToolProvider:
    unknown_tools = set(enabled_tools) - ALL_BUILTIN_TOOL_NAMES
    if unknown_tools:
        unknown = ", ".join(sorted(unknown_tools))
        raise ValueError(f"unknown built-in tool(s): {unknown}")

    provider = LocalToolProvider(provider_name=provider_name)
    enabled = set(enabled_tools)
    for registration in _BUILTIN_TOOL_REGISTRY:
        if registration.name not in enabled:
            continue
        provider.register(
            name=registration.name,
            description=registration.description,
            parameters=registration.parameters,
            func=registration.func,
            category=ToolCategory.BUILTIN,
        )
    return provider
