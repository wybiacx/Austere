#!/usr/bin/env python3
"""Agentic Learn interactive REPL entry point.

Usage (v1 — austere agents):
  python main.py
  python main.py --provider openrouter
  python main.py --stream
  python main.py --mcp --mcp-mode host --mcp-workspace /home/user/projects

Usage (v2 — core_v2 ReAct graph runtime, M4):
  python main.py --v2
  python main.py --v2 --provider openrouter
  python main.py --v2 --mcp
  python main.py --v2 --resume latest
  python main.py --v2 --mcp --mcp-mode host --mcp-workspace /home/user/projects
  python main.py --v2 --mcp --mcp-config ./mcp.servers.json
  python main.py --v2 --token-budget 16000 --compact-threshold 0.8 --max-steps 60
  python main.py --v2 --mcp --mcp-mode host --mcp-workspace /tmp/w --minimal-env --env-allow FOO,BAR
"""

import argparse
import asyncio
import logging
import sys

from app.repl import repl
from app.repl_v2 import repl_v2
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
    parser.add_argument(
        "--mcp-config",
        default=None,
        help="(v2 MCP) Path to a JSON MCP server config file",
    )
    parser.add_argument(
        "--v2",
        action="store_true",
        help="Launch the core_v2 ReAct REPL (graph runtime + typed events, M4)",
    )
    parser.add_argument(
        "--token-budget",
        type=int,
        default=800000,
        help="(v2) Context token budget before compact triggers",
    )
    parser.add_argument(
        "--compact-threshold",
        type=float,
        default=0.8,
        help="(v2) Fraction of token budget that triggers compact (0.0-1.0)",
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        default=60,
        help="(v2) Maximum graph steps per turn",
    )
    parser.add_argument(
        "--minimal-env",
        action="store_true",
        help="(v2 MCP) Only expose whitelisted env vars to bash subprocesses",
    )
    parser.add_argument(
        "--env-allow",
        default="",
        help="(v2 MCP) Extra env vars to inherit (comma-separated), only meaningful with --minimal-env",
    )
    parser.add_argument(
        "--resume",
        nargs="?",
        const="latest",
        default=None,
        metavar="RUN_ID",
        help="(v2) Load a saved run snapshot and continue it if incomplete (default: latest)",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    workspace = None
    if args.mcp_workspace:
        workspace = [path.strip() for path in args.mcp_workspace.split(",") if path.strip()]
    env_allow = None
    if args.env_allow:
        env_allow = [v.strip() for v in args.env_allow.split(",") if v.strip()]

    try:
        if args.v2:
            if not args.mcp and args.mcp_config:
                raise ValueError("--mcp-config requires --mcp")
            asyncio.run(
                repl_v2(
                    args.provider,
                    args.model,
                    use_mcp=args.mcp,
                    mcp_mode=args.mcp_mode,
                    mcp_workspace=workspace,
                    token_budget=args.token_budget,
                    compact_threshold=args.compact_threshold,
                    max_steps=args.max_steps,
                    minimal_env=args.minimal_env,
                    env_allow=env_allow,
                    resume_run_id=args.resume,
                    mcp_config_path=args.mcp_config,
                )
            )
        else:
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
