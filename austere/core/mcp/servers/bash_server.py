"""MCP adapter for Austere first-party POSIX execution tools."""

from __future__ import annotations

import argparse
import sys

from mcp.server.fastmcp import FastMCP

from austere.core.tools.execution import posix

mcp = FastMCP("bash", log_level="WARNING")


@mcp.tool()
def bash(
    command: str,
    explanation: str,
    timeout: int = 30,
    run_in_background: bool = False,
    prefix: str = "",
) -> str:
    """Execute a POSIX shell command and capture stdout, stderr, and exit code."""
    return posix.bash(
        command=command,
        explanation=explanation,
        timeout=timeout,
        run_in_background=run_in_background,
    )


@mcp.tool()
def bash_output(task_id: str) -> str:
    """Read new output from a background bash task started with run_in_background."""
    return posix.bash_output(task_id)


@mcp.tool()
def bash_kill(task_id: str) -> str:
    """Stop a background bash task started with run_in_background."""
    return posix.bash_kill(task_id)


def main() -> None:
    parser = argparse.ArgumentParser(description="MCP bash server")
    parser.add_argument(
        "--mode",
        choices=["sandbox", "host"],
        default="sandbox",
        help="sandbox: isolated temp dir. host: workspace directory with blocklist.",
    )
    parser.add_argument("--workspace", default="", help="Workspace directory for host mode (first entry used as CWD)")
    parser.add_argument("--minimal-env", action="store_true", help="Only inherit whitelisted env vars")
    parser.add_argument("--env-allow", action="append", default=[], help="Extra env vars to inherit (repeatable)")
    parser.add_argument(
        "--trust",
        action="store_true",
        help=(
            "Relax the blocklist to the hard red line only. NOT a security boundary; "
            "safety relies on per-command approval and the selected tool mode."
        ),
    )
    args, _ = parser.parse_known_args()

    workspace = [path.strip() for path in args.workspace.split(",") if path.strip()]
    try:
        posix.configure(
            mode=args.mode,
            workspace=workspace,
            minimal_env=args.minimal_env,
            env_allow=args.env_allow,
            trust=args.trust,
        )
    except (RuntimeError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    mcp.run()


if __name__ == "__main__":
    main()
