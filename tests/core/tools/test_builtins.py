from __future__ import annotations

import pytest

from austere.core.tools.implementations.builtins import build_local_provider
from austere.core.tools.implementations.shared.calc import calculator


def test_calculator_rejects_large_sequence_multiplication():
    assert "multiplication result exceeds limit" in calculator("'x' * 100001")
    assert "multiplication result exceeds limit" in calculator("[1] * 10001")
    assert calculator("'x' * 3") == "xxx"


def test_local_builtin_provider_defaults_to_empty_tool_set():
    provider = build_local_provider()

    assert provider.list() == []


def test_local_builtin_provider_registers_enabled_tools_in_stable_order():
    provider = build_local_provider(enabled_tools={"hash_text", "calculator"})

    assert [definition.name for definition in provider.list()] == ["calculator", "hash_text"]


def test_local_builtin_provider_rejects_unknown_enabled_tool():
    with pytest.raises(ValueError, match="unknown built-in tool"):
        build_local_provider(enabled_tools={"missing_tool"})
