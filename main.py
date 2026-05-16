#!/usr/bin/env python3
"""Agentic Learn interactive REPL entry point.

Usage:
  python main.py
  python main.py --provider openrouter
  python main.py --stream
  python main.py --mcp --mcp-mode host --mcp-workspace /home/user/projects
"""

import argparse
import asyncio
import logging
import sys

from app.repl import repl
from core.logger import setup_logging

setup_logging(level=logging.WARNING)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Agentic Learn — 统一交互式 REPL")
    parser.add_argument("--provider", default="deepseek", choices=["deepseek", "openrouter", "local"])
    parser.add_argument("--model", default=None, help="Model name")
    parser.add_argument("--stream", action="store_true", help="Enable streaming output")
    parser.add_argument("--mcp", action="store_true", help="Use MCP tool servers instead of in-process ToolRegistry")
    parser.add_argument(
        "--mcp-mode",
        default="sandbox",
        choices=["sandbox", "host"],
        help="MCP tool mode: sandbox (safe tools only by default) or host (workspace-restricted)",
    )
    parser.add_argument(
        "--mcp-workspace",
        default=None,
        help="Comma-separated allowed paths for MCP host mode (e.g. /home/user/projects,/tmp/sandbox)",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    workspace = None
    if args.mcp_workspace:
        workspace = [path.strip() for path in args.mcp_workspace.split(",") if path.strip()]

    try:
        asyncio.run(
            repl(
                args.provider,
                args.model,
                stream=args.stream,
                use_mcp=args.mcp,
                mcp_mode=args.mcp_mode,
                mcp_workspace=workspace,
            )
        )
    except (RuntimeError, ValueError) as exc:
        print(f"[FATAL] {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
