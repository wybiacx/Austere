from typing import TYPE_CHECKING, Any

from austere.core.tools.contracts.provider import (
    ClosableToolProvider,
    OutputPersistenceKind,
    PreflightToolProvider,
    PreviewableToolProvider,
    RiskLevel,
    ToolCategory,
    ToolDefinition,
    ToolLLMOptions,
    ToolOutputHandling,
    ToolProvider,
    ToolProviderInfo,
    closable_provider,
    preflight_provider,
    previewable_provider,
)
from austere.core.tools.providers.filtered import FilteredToolProvider, ToolSelection
from austere.core.tools.providers.local import LocalToolProvider
from austere.core.tools.providers.mcp_config import (
    build_mcp_provider,
    load_mcp_server_configs,
)
from austere.core.tools.providers.mcp_server_config import MCPServerConfig

if TYPE_CHECKING:
    from austere.core.tools.providers.mcp import MCPToolProvider


def __getattr__(name: str) -> Any:
    # Importing the MCP SDK is costly; defer it until MCPToolProvider is used.
    if name == "MCPToolProvider":
        from austere.core.tools.providers.mcp import MCPToolProvider

        return MCPToolProvider
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "build_mcp_provider",
    "closable_provider",
    "ClosableToolProvider",
    "FilteredToolProvider",
    "load_mcp_server_configs",
    "LocalToolProvider",
    "MCPServerConfig",
    "MCPToolProvider",
    "OutputPersistenceKind",
    "preflight_provider",
    "PreflightToolProvider",
    "previewable_provider",
    "PreviewableToolProvider",
    "RiskLevel",
    "ToolCategory",
    "ToolDefinition",
    "ToolLLMOptions",
    "ToolOutputHandling",
    "ToolProvider",
    "ToolProviderInfo",
    "ToolSelection",
]
