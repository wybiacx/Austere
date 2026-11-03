"""Application-registered tool providers in runtime assembly."""

from __future__ import annotations

import pytest

from austere.app.factory import HeadlessRuntimeConfig, build_headless_runtime
from austere.app.subagent import SUBAGENT_TOOL_SELECTION
from austere.core.tools.contracts import RiskLevel, ToolDefinition, ToolResult


class _Provider:
    def list(self) -> list[ToolDefinition]:
        return [ToolDefinition(name="app_tool", description="x", schema={"type": "object"}, risk=RiskLevel.SAFE)]

    async def invoke(self, name, arguments) -> ToolResult:
        return ToolResult(status="ok", text="x")


def test_explorer_profile_rejects_extra_tool_providers(monkeypatch, tmp_path):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
    with pytest.raises(ValueError, match="extra_tool_providers"):
        build_headless_runtime(
            HeadlessRuntimeConfig(
                provider="deepseek",
                workspace=str(tmp_path),
                run_store="memory",
                prompt_profile="explorer",
                tool_selection=SUBAGENT_TOOL_SELECTION,
                subagent_tool=False,
                memory_enabled=False,
                skills_enabled=False,
                tool_vision=False,
                extra_tool_providers=(_Provider(),),
            )
        )


@pytest.mark.asyncio
async def test_extra_providers_join_the_tool_surface_after_first_party(monkeypatch, tmp_path):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(
            provider="deepseek", workspace=str(tmp_path), run_store="memory", extra_tool_providers=(_Provider(),)
        )
    )
    await runtime.start(approval_callback=None)
    try:
        names = [definition.name for definition in runtime.tooling.provider.list()]
        assert "app_tool" in names
        assert names.index("read_file") < names.index("app_tool")
    finally:
        await runtime.close()
