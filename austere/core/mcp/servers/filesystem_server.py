"""MCP adapter for Austere first-party filesystem tools."""

from __future__ import annotations

import argparse
import sys
from typing import Any

from mcp.server.fastmcp import FastMCP

from austere.core.tools.filesystem import toolset

mcp = FastMCP("filesystem", log_level="WARNING")


@mcp.tool()
def find_files(
    path: str = ".",
    include: str = "*",
    exclude: str = "",
    max_results: int = 100,
    max_depth: int = 5,
    include_dirs: bool = False,
) -> str:
    """Find files under a path using bounded include/exclude glob matching."""
    return toolset.find_files(
        path=path,
        include=include,
        exclude=exclude,
        max_results=max_results,
        max_depth=max_depth,
        include_dirs=include_dirs,
    )


@mcp.tool()
def read_file(
    path: str,
    offset: int = 0,
    limit: int = -1,
    max_chars: int = toolset._DEFAULT_MAX_CHARS,
    encoding: str = "utf-8",
) -> str:
    """Read a text file from the configured filesystem workspace."""
    return toolset.read_file(path=path, offset=offset, limit=limit, max_chars=max_chars, encoding=encoding)


@mcp.tool()
def write_file(path: str, content: str, encoding: str = "utf-8") -> str:
    """Write text content to a file in the configured filesystem workspace."""
    return toolset.write_file(path=path, content=content, encoding=encoding)


@mcp.tool()
def preview_update_file(
    path: str,
    edits: list[dict[str, Any]],
    max_diff_chars: int = 20_000,
    encoding: str = "utf-8",
) -> str:
    """Preview exact text replacements in an existing file without writing."""
    return toolset.preview_update_file(
        path=path,
        edits=edits,
        max_diff_chars=max_diff_chars,
        encoding=encoding,
    )


@mcp.tool()
def update_file(
    path: str,
    edits: list[dict[str, Any]],
    max_diff_chars: int = 20_000,
    encoding: str = "utf-8",
) -> str:
    """Apply exact text replacements in an existing file and return a unified diff."""
    return toolset.update_file(
        path=path,
        edits=edits,
        max_diff_chars=max_diff_chars,
        encoding=encoding,
    )


@mcp.tool()
def list_directory(path: str = ".", depth: int = 1) -> str:
    """List directory contents in a compact tree format."""
    return toolset.list_directory(path=path, depth=depth)


@mcp.tool()
def grep(
    pattern: str,
    path: str = ".",
    include: str = "*",
    exclude: str = "",
    max_matches: int = 50,
    max_depth: int = 5,
    ignore_case: bool = False,
    literal: bool = False,
    context_lines: int = 0,
) -> str:
    """Search workspace files with bounded, structured grep results."""
    return toolset.grep(
        pattern=pattern,
        path=path,
        include=include,
        exclude=exclude,
        max_matches=max_matches,
        max_depth=max_depth,
        ignore_case=ignore_case,
        literal=literal,
        context_lines=context_lines,
    )


@mcp.tool()
def file_info(path: str) -> str:
    """Return metadata for a file or directory."""
    return toolset.file_info(path=path)


def main() -> None:
    parser = argparse.ArgumentParser(description="MCP filesystem server")
    parser.add_argument(
        "--mode",
        choices=["sandbox", "host"],
        default="sandbox",
        help="sandbox: private temp root with relative paths only. host: workspace-restricted",
    )
    parser.add_argument("--workspace", default="", help="Comma-separated list of allowed paths (host mode only)")
    args, _ = parser.parse_known_args()

    workspace = [path.strip() for path in args.workspace.split(",") if path.strip()]
    try:
        toolset.configure(mode=args.mode, workspace=workspace)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    mcp.run()


if __name__ == "__main__":
    main()
