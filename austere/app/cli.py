"""austere CLI — v2 ReAct REPL entry point.

Usage:
  austere                              # MCP host mode, workspace = cwd
  austere --no-mcp                     # local tools only
  austere --mcp-mode sandbox           # sandbox mode
  austere --provider openrouter
  austere --resume                    # load latest saved run; continue if executable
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
from pathlib import Path

from dotenv import load_dotenv

from austere.app.config import resolve_config, resolve_model_name
from austere.app.repl import repl_v2
from austere.app.runtime import AgentRuntimeV2, _build_default_policy
from austere.core.tools.providers import load_mcp_server_configs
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
        default=100,
        help="Maximum automatic node steps per turn before pause/stop/completion",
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
        "--trust",
        action="store_true",
        help=(
            "Relax the bash/shell blocklist to the hard red line only (irreversible disk/boot "
            "destruction, privilege escalation, fork bombs). Allows networking, downloads, and "
            "inline scripts. NOT a security boundary: inline interpreters make the path guardrail "
            "best-effort and host mode has no OS isolation, so safety then relies on per-command "
            "approval — keep approval manual, or use sandbox mode for untrusted work. Cannot be "
            "combined with --mcp-config."
        ),
    )
    parser.add_argument(
        "--resume",
        nargs="?",
        const="latest",
        default=None,
        metavar="RUN_ID",
        help="Load a saved run snapshot; executable incomplete runs continue, waiting runs await input",
    )
    return parser


def _load_env_file() -> None:
    load_dotenv(dotenv_path=Path.cwd() / ".env", override=True)


def main():
    setup_logging(level=logging.WARNING)
    _load_env_file()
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
        if args.trust and args.mcp_config:
            raise ValueError(
                "--trust cannot be used with --mcp-config; a custom config is used as-is, "
                "so put per-server '--trust' in that server's args instead."
            )

        asyncio.run(
            _run(
                args,
                use_mcp=use_mcp,
                workspace=workspace,
                env_allow=env_allow,
            )
        )
    except (RuntimeError, ValueError) as exc:
        print(f"[FATAL] {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


async def _run(
    args: argparse.Namespace,
    *,
    use_mcp: bool,
    workspace: list[str] | None,
    env_allow: list[str] | None,
) -> None:
    # The policy is constructed exactly once and threaded through both the
    # frontend (so Shift+Tab / /approval can flip auto_approve) and the
    # runtime (so ToolExecutor reads the same instance). Routing it through
    # a single owner here prevents the frontend and executor from ever
    # diverging on which PolicySet is "live".
    policy = _build_default_policy()
    frontend = TerminalFrontend(policy)

    model_name = resolve_model_name(args.provider, args.model)
    llm_config = resolve_config(args.provider, model_name)
    frontend.set_status(
        mode="react-v2",
        provider=args.provider,
        model=model_name,
        mcp=use_mcp,
    )

    runtime = AgentRuntimeV2(
        llm_config=llm_config,
        policy=policy,
        use_mcp=use_mcp,
        mcp_mode=args.mcp_mode,
        mcp_workspace=workspace,
        mcp_trust=args.trust,
        max_auto_steps=args.max_steps,
        token_budget=args.token_budget,
        compact_threshold=args.compact_threshold,
        minimal_env=args.minimal_env,
        env_allow=env_allow or [],
        autosave=True,
        mcp_server_configs=load_mcp_server_configs(args.mcp_config) if args.mcp_config else None,
    )
    try:
        await runtime.start(approval_callback=frontend.request_tool_approval)
        # Derive the TRUST indicator from the resolved server args, not the raw
        # CLI flag, so it stays truthful for default and custom-config runs alike.
        frontend.set_status(trust=runtime.execution_trust_active())
        frontend.print_banner(args.provider, model_name, mcp=use_mcp)
        await repl_v2(runtime, frontend, resume_run_id=args.resume)
    finally:
        await runtime.close()


if __name__ == "__main__":
    main()
