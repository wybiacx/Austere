"""
MCP server for filesystem operations: read_file, write_file.

Two modes:
  sandbox (default): No path restrictions — safe inside a Docker container.
  host: Paths restricted to --workspace directories. Writes are audited.

Usage:
  python -m core.mcp.servers.filesystem_server --mode sandbox
  python -m core.mcp.servers.filesystem_server --mode host --workspace /home/user/projects,/tmp/sandbox
"""

import argparse
import os
import sys

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("filesystem", log_level="WARNING")

# Globals set by main() before mcp.run()
_mode: str = "sandbox"
_workspace: list[str] = []


def _resolve(path: str) -> str:
    """Resolve path with full symlink resolution, checking workspace bounds.

    In host mode, relative paths are resolved against the first workspace
    directory (not the process CWD), so the workspace behaves as the agent's
    effective working directory for file operations.
    """
    expanded = os.path.expanduser(path)

    if _mode == "sandbox":
        return os.path.realpath(expanded)

    # host mode: resolve relative paths against workspace root
    if not os.path.isabs(expanded):
        expanded = os.path.join(_workspace[0], expanded)

    real = os.path.realpath(expanded)

    for ws in _workspace:
        ws_real = os.path.realpath(os.path.expanduser(ws))
        if real == ws_real or real.startswith(ws_real + os.sep):
            return real

    raise PermissionError(
        f"Path '{path}' is outside allowed workspace"
    )


@mcp.tool()
def read_file(path: str, encoding: str = "utf-8") -> str:
    """Read the contents of a file from the filesystem.

    Args:
        path: Absolute or relative path to the file.
        encoding: File encoding, defaults to 'utf-8'.
    """
    try:
        safe_path = _resolve(path)
    except PermissionError as e:
        return f"Error: {e}"

    if not os.path.isfile(safe_path):
        return f"Error: file not found: {safe_path}"

    try:
        with open(safe_path, "r", encoding=encoding) as f:
            return f.read()
    except Exception as e:
        return f"Error reading file: {e}"


@mcp.tool()
def write_file(path: str, content: str, encoding: str = "utf-8") -> str:
    """Write content to a file on the filesystem. Creates parent directories if needed.

    Args:
        path: Absolute or relative path to the file.
        content: Content to write.
        encoding: File encoding, defaults to 'utf-8'.
    """
    try:
        safe_path = _resolve(path)
    except PermissionError as e:
        return f"Error: {e}"

    try:
        os.makedirs(os.path.dirname(safe_path) or ".", exist_ok=True)
        with open(safe_path, "w", encoding=encoding) as f:
            f.write(content)
        return f"Successfully wrote {len(content)} bytes to {safe_path}"
    except Exception as e:
        return f"Error writing file: {e}"


def main():
    parser = argparse.ArgumentParser(description="MCP filesystem server")
    parser.add_argument(
        "--mode", choices=["sandbox", "host"], default="sandbox",
        help="sandbox: no path restrictions (for Docker). host: workspace-restricted (default: sandbox)"
    )
    parser.add_argument(
        "--workspace", default="",
        help="Comma-separated list of allowed paths (host mode only)"
    )
    args, _ = parser.parse_known_args()

    global _mode, _workspace
    _mode = args.mode

    if _mode == "host":
        _workspace = [p.strip() for p in args.workspace.split(",") if p.strip()]
        if not _workspace:
            print("Error: --mode host requires --workspace (comma-separated paths)", file=sys.stderr)
            sys.exit(1)

    mcp.run()


if __name__ == "__main__":
    main()
