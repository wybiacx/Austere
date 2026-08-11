from __future__ import annotations

import pytest

from austere.core.tools.providers.composite import CompositeToolProvider
from austere.core.tools.providers.local import LocalToolProvider


@pytest.mark.asyncio
async def test_composite_tool_provider_routes_invocations_and_closes():
    from austere.core.tools.contracts.preview import ToolPreflight

    closed: list[str] = []
    first = LocalToolProvider(provider_name="first")
    first.register(
        "one",
        "First tool.",
        {"type": "object", "properties": {}},
        lambda: "first",
        preflight=lambda: ToolPreflight(tool="one", status="ok"),
    )
    second = LocalToolProvider(provider_name="second")
    second.register(
        "two",
        "Second tool.",
        {"type": "object", "properties": {}},
        lambda: "second",
    )

    async def close_second():
        closed.append("second")

    second.close = close_second
    provider = CompositeToolProvider([first, second])

    assert [definition.name for definition in provider.list()] == ["one", "two"]
    assert await provider.invoke("one", {}) == await first.invoke("one", {})
    assert await provider.preflight("one", {}) == ToolPreflight(tool="one", status="ok")
    assert (await provider.invoke("two", {})).text == "second"
    await provider.close()
    assert closed == ["second"]


def test_composite_tool_provider_rejects_duplicate_tool_names():
    first = LocalToolProvider()
    second = LocalToolProvider()
    for provider in (first, second):
        provider.register("same", "Duplicate.", {"type": "object", "properties": {}}, lambda: "ok")

    with pytest.raises(RuntimeError, match="Duplicate tool name 'same'"):
        CompositeToolProvider([first, second])
