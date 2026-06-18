"""MCP adapter for Austere first-party Windows execution tools."""

from __future__ import annotations

import argparse
import os
import sys

from mcp.server.fastmcp import FastMCP

from austere.core.tools.execution import windows

mcp = FastMCP("shell", log_level="WARNING")


@mcp.tool()
def shell(
    command: str,
    explanation: str,
    timeout: int = 30,
    run_in_background: bool = False,
    prefix: str = "",
) -> str:
    """Execute a Windows shell command and capture stdout, stderr, and exit code."""
    return windows.shell(
        command=command,
        explanation=explanation,
        timeout=timeout,
        run_in_background=run_in_background,
    )


@mcp.tool()
def shell_output(task_id: str) -> str:
    """Read new output from a background shell task started with run_in_background."""
    return windows.shell_output(task_id)


@mcp.tool()
def shell_kill(task_id: str) -> str:
    """Stop a background shell task started with run_in_background."""
    return windows.shell_kill(task_id)


def main() -> None:
    parser = argparse.ArgumentParser(description="MCP Windows shell server")
    parser.add_argument(
        "--mode",
        choices=["sandbox", "host"],
        default="sandbox",
        help="host: workspace directory with blocklist. sandbox is unsupported on Windows.",
    )
    parser.add_argument("--workspace", default="", help="Workspace directory for host mode (first entry used as CWD)")
    parser.add_argument("--minimal-env", action="store_true", help="Only inherit whitelisted env vars")
    parser.add_argument("--env-allow", action="append", default=[], help="Extra env vars to inherit (repeatable)")
    parser.add_argument(
        "--backend",
        choices=["auto", "powershell", "cmd"],
        default="auto",
        help="Windows shell backend",
    )
    parser.add_argument(
        "--trust",
        action="store_true",
        help=(
            "Relax the blocklist to the hard red line only. NOT a security boundary; "
            "safety relies on per-command approval."
        ),
    )
    args, _ = parser.parse_known_args()

    if os.name != "nt":
        print("Error: shell_server is intended for Windows. Use bash_server on POSIX systems.", file=sys.stderr)
        sys.exit(1)

    workspace = [path.strip() for path in args.workspace.split(",") if path.strip()]
    try:
        windows.configure(
            mode=args.mode,
            workspace=workspace,
            minimal_env=args.minimal_env,
            env_allow=args.env_allow,
            backend=args.backend,
            trust=args.trust,
        )
    except (RuntimeError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    mcp.run()


if __name__ == "__main__":
    main()
