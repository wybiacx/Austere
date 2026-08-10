from __future__ import annotations

import pytest

from austere.core.tools.contracts.preview import ToolPreflight, ToolPreview
from austere.core.tools.contracts.provider import RiskLevel, ToolDefinition
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.providers.filtered import FilteredToolProvider, ToolSelection


class _FakeProvider:
    """Records optional-protocol delegation so wrapper passthrough is testable."""

    def __init__(self, definitions: list[ToolDefinition]):
        self._definitions = definitions
        self.closed = False
        self.previewed: list[str] = []
        self.preflighted: list[str] = []

    def list(self) -> list[ToolDefinition]:
        return list(self._definitions)

    async def invoke(self, name: str, arguments: dict) -> ToolResult:
        return ToolResult(status="ok", text=f"invoked {name}")

    async def preview(self, name: str, arguments: dict) -> ToolPreview | None:
        self.previewed.append(name)
        return None

    async def preflight(self, name: str, arguments: dict) -> ToolPreflight | None:
        self.preflighted.append(name)
        return None

    async def close(self) -> None:
        self.closed = True


def _defs() -> list[ToolDefinition]:
    return [
        ToolDefinition(name="read_file", description="", schema={}, risk=RiskLevel.READS_FS),
        ToolDefinition(name="write_file", description="", schema={}, risk=RiskLevel.WRITES_FS),
        ToolDefinition(name="bash", description="", schema={}, risk=RiskLevel.RUNS_CODE),
        ToolDefinition(name="ask_user_question", description="", schema={}, risk=RiskLevel.USER_INPUT),
        ToolDefinition(name="calculator", description="", schema={}, risk=RiskLevel.SAFE),
    ]


def _names(provider) -> set[str]:
    return {d.name for d in provider.list()}


def test_deny_names_removes_only_that_tool():
    inner = _FakeProvider(_defs())
    filtered = FilteredToolProvider(inner, ToolSelection(deny_names=frozenset({"ask_user_question"})))
    names = _names(filtered)
    assert "ask_user_question" not in names
    # other SAFE tools survive — name filtering is exact, not risk-wide.
    assert "calculator" in names
    assert names == {"read_file", "write_file", "bash", "calculator"}


def test_allow_names_is_a_whitelist():
    inner = _FakeProvider(_defs())
    filtered = FilteredToolProvider(inner, ToolSelection(allow_names=frozenset({"read_file", "calculator"})))
    assert _names(filtered) == {"read_file", "calculator"}


def test_allow_risks_keeps_only_matching_risk():
    inner = _FakeProvider(_defs())
    filtered = FilteredToolProvider(
        inner, ToolSelection(allow_risks=frozenset({RiskLevel.SAFE, RiskLevel.READS_FS}))
    )
    assert _names(filtered) == {"read_file", "calculator"}


def test_deny_risks_removes_matching_risk():
    inner = _FakeProvider(_defs())
    filtered = FilteredToolProvider(
        inner, ToolSelection(deny_risks=frozenset({RiskLevel.WRITES_FS, RiskLevel.RUNS_CODE}))
    )
    assert _names(filtered) == {"read_file", "ask_user_question", "calculator"}


def test_deny_wins_over_allow():
    inner = _FakeProvider(_defs())
    # allow_names would keep read_file, but deny_names removes it — deny wins.
    filtered = FilteredToolProvider(
        inner,
        ToolSelection(
            allow_names=frozenset({"read_file", "calculator"}),
            deny_names=frozenset({"read_file"}),
        ),
    )
    assert _names(filtered) == {"calculator"}


def test_empty_selection_is_identity():
    sel = ToolSelection()
    assert sel.is_empty()
    inner = _FakeProvider(_defs())
    filtered = FilteredToolProvider(inner, sel)
    assert _names(filtered) == _names(inner)


def test_allows_name_risk_predicts_listing_without_definitions():
    # The name-level predicate must agree with allows() on the static risk,
    # so callers can predict a known tool's listing before a provider exists.
    sel = ToolSelection(
        allow_risks=frozenset({RiskLevel.SAFE, RiskLevel.READS_FS}),
        deny_names=frozenset({"bash_output"}),
    )
    for definition in _defs():
        assert sel.allows_name_risk(definition.name, definition.risk) == sel.allows(definition)
    assert sel.allows_name_risk("read_file", RiskLevel.READS_FS)
    assert not sel.allows_name_risk("bash", RiskLevel.RUNS_CODE)
    assert not sel.allows_name_risk("bash_output", RiskLevel.READS_FS)


@pytest.mark.asyncio
async def test_invoke_denies_filtered_tool_defensively():
    inner = _FakeProvider(_defs())
    filtered = FilteredToolProvider(inner, ToolSelection(deny_names=frozenset({"ask_user_question"})))
    result = await filtered.invoke("ask_user_question", {})
    assert result.status == "denied"
    # an allowed tool still passes through.
    ok = await filtered.invoke("read_file", {})
    assert ok.status == "ok"


@pytest.mark.asyncio
async def test_delegates_preview_preflight_close():
    inner = _FakeProvider(_defs())
    filtered = FilteredToolProvider(inner, ToolSelection(deny_names=frozenset({"bash"})))
    await filtered.preview("read_file", {})
    await filtered.preflight("write_file", {})
    await filtered.close()
    assert inner.previewed == ["read_file"]
    assert inner.preflighted == ["write_file"]
    assert inner.closed is True
