"""austere CLI — v2 ReAct REPL entry point.

Usage:
  austere                              # MCP host mode, workspace = cwd
  austere --no-mcp                     # local tools only
  austere --mcp-mode sandbox           # sandbox mode
  austere --provider openrouter
  austere --resume                    # load latest saved run and continue if incomplete
  austere --resume <run-id>           # load a specific saved run
  austere --mcp-workspace /foo,/bar    # custom workspace paths
  austere --mcp-config ./mcp.servers.json
  austere --token-budget 32000 --compact-threshold 0.7
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys

from austere.app.repl import repl_v2
from austere.app.runtime import _build_default_policy
from austere.logging import setup_logging
from austere.tui.frontend import TerminalFrontend


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="austere",
        description="Austere — LLM agent REPL (v2 graph runtime)",
    )
    parser.add_argument(
        "--provider",
        default="deepseek",
        choices=["deepseek", "openrouter", "local"],
        help="LLM provider (default: deepseek)",
    )
    parser.add_argument(
        "--model",
        default="deepseek-v4-pro",
        help="Model name (default: deepseek-v4-pro)",
    )
    parser.add_argument(
        "--no-mcp",
        action="store_true",
        help="Use local tools instead of MCP servers",
    )
    parser.add_argument(
        "--mcp-mode",
        default="host",
        choices=["sandbox", "host"],
        help="MCP tool mode (default: host)",
    )
    parser.add_argument(
        "--mcp-workspace",
        default=None,
        help="Comma-separated workspace paths for host mode (default: current directory)",
    )
    parser.add_argument(
        "--mcp-config",
        default=None,
        help="Path to a JSON MCP server config file",
    )
    parser.add_argument(
        "--token-budget",
        type=int,
        default=200000,
        help="Context token budget before compact triggers",
    )
    parser.add_argument(
        "--compact-threshold",
        type=float,
        default=0.8,
        help="Fraction of token budget that triggers compact (0.0-1.0)",
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        default=60,
        help="Maximum graph steps per turn",
    )
    parser.add_argument(
        "--minimal-env",
        action="store_true",
        help="Only expose whitelisted env vars to bash subprocesses",
    )
    parser.add_argument(
        "--env-allow",
        default="",
        help="Extra env vars to inherit (comma-separated), only meaningful with --minimal-env",
    )
    parser.add_argument(
        "--resume",
        nargs="?",
        const="latest",
        default=None,
        metavar="RUN_ID",
        help="Load a saved run snapshot and continue it if incomplete (default: latest)",
    )
    return parser


def main():
    setup_logging(level=logging.WARNING)
    args = build_parser().parse_args()

    use_mcp = not args.no_mcp
    workspace = None
    if use_mcp and args.mcp_mode == "host":
        if args.mcp_workspace:
            workspace = [p.strip() for p in args.mcp_workspace.split(",") if p.strip()]
        else:
            workspace = [os.getcwd()]

    env_allow = None
    if args.env_allow:
        env_allow = [v.strip() for v in args.env_allow.split(",") if v.strip()]

    try:
        if not use_mcp and args.mcp_config:
            raise ValueError("--mcp-config cannot be used with --no-mcp")

        policy = _build_default_policy()
        frontend = TerminalFrontend(policy)

        asyncio.run(
            repl_v2(
                args.provider,
                args.model,
                frontend=frontend,
                policy=policy,
                use_mcp=use_mcp,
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
    except (RuntimeError, ValueError) as exc:
        print(f"[FATAL] {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
