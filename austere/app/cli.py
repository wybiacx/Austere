"""austere CLI — v2 ReAct REPL entry point.

Usage:
  austere                              # host by default on Windows; sandbox-preferred on Linux/macOS
  austere --tool-mode host             # force host mode (no OS isolation)
  austere --provider openrouter
  austere --resume                    # load latest saved run; continue if executable
  austere --resume <run-id>           # load a specific saved run
  austere --run-store memory            # use in-memory persistence (no disk)
  austere --workspace /foo,/bar        # custom workspace paths
  austere --mcp-config config/mcp.local.json  # add external MCP servers
  austere --token-budget 200000 --compact-threshold 0.7
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.metadata
import logging
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from austere.app.config import (
    SUPPORTED_PROVIDERS,
    list_prompt_presets,
    resolve_prompt_profile,
    resolve_reasoning_display,
    resolve_sandbox_writable,
    resolve_tui_theme,
)
from austere.app.credentials import ensure_private_directory
from austere.app.factory import assemble_runtime, build_run_store, resolve_model_setup
from austere.app.model_selection import ModelSelection
from austere.app.notices import notice
from austere.app.onboarding import needs_setup
from austere.app.repl import repl_v2
from austere.app.session import AgentSession
from austere.app.settings_file import TUI_THEMES, Settings, load_settings
from austere.app.subagent import build_subagent_spawn_executor
from austere.app.views import build_shell_task_detail, build_shell_task_rows, build_subagent_panel_rows
from austere.core.persistence import RunStore
from austere.core.tools.flow.policy import build_default_tool_policy
from austere.core.tools.providers import load_mcp_server_configs
from austere.logging import setup_logging
from austere.tui.adapter import TerminalAdapter
from austere.tui.console import interactive_terminal
from austere.tui.screens import print_fatal
from austere.tui.setup import run_setup

_IS_WINDOWS = os.name == "nt"


def _get_version() -> str:
    """Return the installed Austere version, or 'unknown'."""
    try:
        return importlib.metadata.version("austere")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="austere",
        description="Austere — LLM agent REPL (v2 graph runtime)",
    )
    parser.add_subparsers(dest="command").add_parser(
        "init",
        help="Set up a service, API key and default model without starting a session",
    )
    parser.add_argument(
        "--provider",
        default=None,
        help=(
            "LLM provider: a built-in name "
            f"({', '.join(SUPPORTED_PROVIDERS)}) or a provider alias defined in "
            "~/.austere/setting.json (default: setting.json 'active', else deepseek)"
        ),
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Model name, or a model alias when --provider is a setting.json alias",
    )
    parser.add_argument(
        "--prompt",
        default=None,
        metavar="NAME",
        help=(
            "Built-in or user-configured system prompt preset (see --list-prompts); "
            "'react' explicitly selects the built-in persona (overriding prompts.active). "
            "Default: setting.json prompts.active, else the built-in persona"
        ),
    )
    parser.add_argument(
        "--list-prompts",
        action="store_true",
        help="List effective prompt presets and their sources without starting a session",
    )
    parser.add_argument(
        "--tool-mode",
        default=None,
        choices=["sandbox", "host"],
        help=(
            "Built-in tool mode. Default: host on Windows; sandbox on Linux/macOS, auto-degrading to host "
            "when no OS sandbox backend is available. sandbox wraps shell commands in an OS sandbox "
            "(Seatbelt on macOS, bwrap on Linux): writes confined to the workspace and /tmp; network is not "
            "isolated (host 127.0.0.1 services and external hosts reachable). An explicit --tool-mode sandbox "
            "on a host without a backend errors instead of degrading."
        ),
    )
    parser.add_argument(
        "--theme",
        default=None,
        choices=TUI_THEMES,
        help=(
            "Terminal color theme. auto reads COLORFGBG at startup and falls back to dark. "
            "Default: setting.json tui.theme, else auto"
        ),
    )
    parser.add_argument(
        "--mcp-mode",
        dest="tool_mode",
        choices=["sandbox", "host"],
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--workspace",
        default=None,
        help="Comma-separated workspace paths (default: current directory)",
    )
    parser.add_argument(
        "--mcp-workspace",
        dest="workspace",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--mcp-config",
        default=None,
        help="Path to a JSON MCP server config file",
    )
    parser.add_argument(
        "--token-budget",
        type=int,
        default=None,
        help="Main-agent context token budget before compact triggers (default: provider-specific)",
    )
    parser.add_argument(
        "--compact-threshold",
        type=float,
        default=None,
        help="Main-agent compact ratio (0 < ratio <= 1), reserving at least 40k tokens; default setting.json or 0.9",
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        default=None,
        help="Optional main-agent debug cap for automatic node steps per turn before pause/stop/completion",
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
        "--sandbox-writable",
        default=None,
        help=(
            "Comma-separated extra writable directories for --tool-mode sandbox, treated like workspace "
            "roots (git metadata stays read-only). Overrides setting.json sandbox.writable entirely "
            "(pass an empty value to clear it); ignored with a warning in host mode."
        ),
    )
    parser.add_argument(
        "--no-auto-plan",
        action="store_true",
        help=(
            "Do not register the enter_plan_mode tool, so the agent cannot enter "
            "plan mode on its own; /plan and @planner keep working"
        ),
    )
    parser.add_argument(
        "--no-auto-wake",
        action="store_true",
        help=(
            "Do not wake the agent automatically while the REPL is idle when "
            "a background bash task exits or a background subagent completes; "
            "completion notices then arrive with the next user message or "
            "tool batch instead"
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
    parser.add_argument(
        "--run-store",
        default="sqlite",
        choices=["sqlite", "memory"],
        help="Run persistence backend (default: sqlite)",
    )
    parser.add_argument(
        "--run-store-path",
        default=str(Path.home() / ".austere"),
        help="Run persistence directory (default: ~/.austere)",
    )
    parser.add_argument(
        "--no-memory",
        action="store_true",
        help="Disable austere://memory resources and memory instruction injection for this run",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {_get_version()}",
    )
    return parser


def _load_env_file() -> None:
    load_dotenv(dotenv_path=Path.cwd() / ".env", override=True)


def _setup() -> bool:
    try:
        return run_setup()
    except (OSError, ValueError) as exc:
        print_fatal(f"Setup failed: {exc}")
        raise SystemExit(1) from None


def main():
    parser = build_parser()
    args = parser.parse_args()
    if args.command == "init":
        if sys.argv[1:] != ["init"]:
            parser.error("Run 'austere init' without session options.")
        if _setup():
            print("Run 'austere' from your project to start chatting.")
        return
    # Discovery output (--list-prompts) must not write anything; a session run
    # keeps full records — tracebacks included — in the log file, while the
    # terminal shows only one-line notices (see austere.tui.session). When the
    # file cannot be opened the terminal keeps the details instead.
    log_file = setup_logging(level=logging.WARNING, log_file=None if args.list_prompts else _session_log_path(args))

    if args.list_prompts:
        try:
            _print_prompt_presets(load_settings())
        except ValueError as exc:
            print_fatal(str(exc))
            raise SystemExit(1) from exc
        return

    _load_env_file()
    if interactive_terminal() and args.resume is None and args.provider is None and args.model is None:
        try:
            first_run = needs_setup(load_settings())
        except ValueError as exc:
            print_fatal(str(exc))
            raise SystemExit(1) from None
        if first_run and not _setup():
            return

    if args.workspace:
        workspace = [p.strip() for p in args.workspace.split(",") if p.strip()]
    else:
        workspace = [os.getcwd()]

    env_allow = None
    if args.env_allow:
        env_allow = [v.strip() for v in args.env_allow.split(",") if v.strip()]

    # None = not passed (fall through to setting.json); an explicit empty value
    # parses to [] and clears the file configuration (whole-list override).
    sandbox_writable = None
    if args.sandbox_writable is not None:
        sandbox_writable = [p.strip() for p in args.sandbox_writable.split(",") if p.strip()]

    try:
        asyncio.run(
            _run(
                args,
                workspace=workspace,
                env_allow=env_allow,
                sandbox_writable=sandbox_writable,
                log_file=log_file,
            )
        )
    except (RuntimeError, ValueError) as exc:
        print_fatal(str(exc))
        raise SystemExit(1) from exc


def _print_prompt_presets(settings: Settings | None) -> None:
    # CLI discovery output: no TUI, runtime, model credentials, or file-body reads.
    print("NAME\tSOURCE\tDEFAULT\tOVERRIDES\tLOCATION\tDESCRIPTION")
    for choice in list_prompt_presets(settings):
        location = str(choice.path) if choice.path is not None else "<built-in profile>"
        print(
            f"{choice.name}\t{choice.source}\t{'*' if choice.is_default else '-'}\t"
            f"{'builtin' if choice.overrides_builtin else '-'}\t{location}\t{choice.description}"
        )


async def _run(
    args: argparse.Namespace,
    *,
    workspace: list[str] | None,
    env_allow: list[str] | None,
    sandbox_writable: list[str] | None = None,
    log_file: Path | None = None,
) -> None:
    # The policy is constructed exactly once and threaded through both the
    # frontend (so Shift+Tab / /approval can flip auto_approve) and the
    # runtime (so ToolExecutor reads the same instance). Routing it through
    # a single owner here prevents the frontend and executor from ever
    # diverging on which PolicySet is "live".
    policy = build_default_tool_policy()
    # Settings load before the adapter: the theme must be chosen before the
    # first console exists (output_session creates it).
    settings = load_settings()
    adapter = TerminalAdapter(policy, log_file=log_file, theme=resolve_tui_theme(args.theme, settings))
    with adapter.output_session():
        if log_file is None:
            adapter.print_notice(notice("logging.file_unavailable", path=_log_dir(args) / "austere.log"))
        await _run_configured(
            args,
            adapter,
            policy,
            settings,
            workspace=workspace,
            env_allow=env_allow,
            sandbox_writable=sandbox_writable,
        )


async def _run_configured(args, adapter, policy, settings, *, workspace, env_allow, sandbox_writable) -> None:
    # Precedence: CLI arg > setting.json (model > provider defaults) > default.
    setup = resolve_model_setup(
        settings,
        provider=args.provider,
        model=args.model,
        token_budget=args.token_budget,
        compact_threshold=args.compact_threshold,
        max_steps=args.max_steps,
    )
    # Main-surface persona precedence: --prompt > setting.json prompts.active >
    # built-in react. Fail-closed: an unknown preset or a missing/empty preset
    # file errors at startup instead of silently using the built-in persona.
    custom_prompt_profile = resolve_prompt_profile(args.prompt, settings)
    model_name = setup.llm_config["model_name"]
    reasoning_display = resolve_reasoning_display(setup.llm_config)
    # Extra writable roots only mean something in sandbox mode: host mode is
    # writable everywhere, so warn (not error) and drop them — the same
    # setting.json stays usable across both modes.
    tool_mode = _resolve_tool_mode(args.tool_mode, adapter)
    resolved_sandbox_writable = resolve_sandbox_writable(sandbox_writable, settings)
    if resolved_sandbox_writable and tool_mode != "sandbox":
        adapter.print_notice(notice("sandbox.writable_ignored"))
        resolved_sandbox_writable = []
    model_selection = ModelSelection(
        settings=settings,
        provider=setup.provider,
        model=setup.model,
        token_budget=args.token_budget,
        compact_threshold=args.compact_threshold,
        max_steps=args.max_steps,
    )
    subagent_executor = build_subagent_spawn_executor(
        settings=settings,
        parent_provider=setup.provider,
        parent_model=setup.model,
        parent_selection=model_selection.parent_selection,
        workspaces=workspace,
    )
    runtime = assemble_runtime(
        settings,
        setup,
        workspaces=workspace,
        subagent_executor=subagent_executor,
        policy=policy,
        tool_mode=tool_mode,
        prompt_profile=custom_prompt_profile if custom_prompt_profile is not None else "react",
        plan_mode_tool=not args.no_auto_plan,
        minimal_env=args.minimal_env,
        env_allow=env_allow or [],
        sandbox_writable=resolved_sandbox_writable,
        autosave=True,
        run_store_path=args.run_store_path,
        memory_enabled=not args.no_memory,
        run_store=_run_store(args),
        resume_command_base=_resume_command_base(args),
        mcp_server_configs=load_mcp_server_configs(args.mcp_config) if args.mcp_config else None,
        mcp_stderr_log=_log_dir(args) / "mcp.log",
        # The interactive (tty) REPL is the notification consumer (reminder
        # channels + wake doorbell), so backgrounding is honest there. Piped
        # stdin has no wake consumer and EOF-then-close would cancel any
        # spawn still running in the final line's turn — sync explore keeps
        # the results in the pipe output instead (headless discipline).
        subagent_background=adapter.interactive,
        reminder_tools=adapter.interactive and not args.no_auto_wake,
    )
    adapter.remember_bash_prefix_callback = runtime.remember_bash_approval_prefix
    adapter.display_path_mapper = runtime.resource_resolver.display_uri_for_path
    # Relative paths resolve against the first workspace root, so that root is
    # the one in-workspace paths display relative to.
    adapter.set_workspace_root(runtime.workspace.roots[0])
    # Both providers project core registry snapshots into app/views row models
    # (the TUI never consumes core registry types) and are called fresh at
    # render time — the run object is replaced on resume.
    adapter.shell_rows_provider = lambda: build_shell_task_rows(runtime)
    adapter.shell_detail_provider = lambda task_id: build_shell_task_detail(runtime, task_id)
    if runtime.subagent_registry is not None:
        # Live subagent chip / expanded group: progress bypasses the
        # RunEventSink on purpose — background tasks keep acting while the main
        # run pauses at HumanNode.
        adapter.subagent_rows_provider = lambda: build_subagent_panel_rows(runtime)
        runtime.subagent_registry.set_progress_listener(adapter.on_subagent_progress)
    if runtime.bash_approval_prefix_store.last_error:
        adapter.print_notice(notice("approval.prefix_store_error", error=runtime.bash_approval_prefix_store.last_error))
    session = AgentSession(
        runtime,
        events=adapter,
        interactions=adapter,
        mode="react-v2",
        model=model_name,
        reasoning=reasoning_display,
        mcp_enabled=bool(args.mcp_config),
        background_wake=not args.no_auto_wake,
        model_selection=model_selection,
    )
    try:
        await runtime.start(
            approval_callback=adapter.request_tool_approval,
            user_question_callback=adapter.request_user_questions,
        )
        # One full-screen application owns interactive output and input;
        # non-TTY runs keep plain text output without terminal control codes.
        async with adapter.interactive_session(session):
            # interactive_session() binds the session, which already pushes the
            # initial status to the toolbar — no need to recompute it here.
            adapter.print_banner(session.model, mcp=session.mcp_enabled, reasoning=session.reasoning)
            await repl_v2(session, adapter, resume_run_id=args.resume)
    finally:
        await runtime.close()


def _run_store(args: argparse.Namespace) -> RunStore | None:
    return build_run_store(args.run_store, Path(args.run_store_path).expanduser())


def _session_log_path(args: argparse.Namespace) -> Path | None:
    directory = _log_dir(args)
    root = Path.home() / ".austere"
    if directory.is_relative_to(root):
        # A recursive mkdir for logs would otherwise create the settings root
        # with the process umask (often group-writable on shared machines).
        try:
            ensure_private_directory(root)
        except (OSError, ValueError):
            return None  # File logging is optional. Setup reports unsafe permissions.
    return directory / "austere.log"


def _log_dir(args: argparse.Namespace) -> Path:
    return Path(args.run_store_path).expanduser() / "logs"


def _resolve_tool_mode(requested: str | None, adapter) -> str:
    """Resolve the effective built-in tool mode at startup.

    An explicit ``--tool-mode`` value passes through unchanged: an explicit
    ``sandbox`` on a backend-less host is left fail-closed (the deeper
    ``configure_bash_sandbox`` guard errors rather than silently degrading a
    deliberate isolation request). The implicit default is ``host`` on
    Windows. Linux and macOS prefer ``sandbox`` when a backend exists and fall
    back to ``host`` with an info line when one is unavailable.
    """
    if requested is not None:
        return requested
    if _IS_WINDOWS:
        return "host"

    from austere.core.tools.implementations.shell.posix import sandbox_backend_available

    if sandbox_backend_available():
        return "sandbox"
    adapter.print_notice(notice("sandbox.unavailable"))
    return "host"


def _resume_command_base(args: argparse.Namespace) -> tuple[str, ...]:
    command = ["austere"]
    if args.run_store != "sqlite":
        command.extend(["--run-store", args.run_store])
    default_path = str(Path.home() / ".austere")
    if args.run_store_path != default_path:
        command.extend(["--run-store-path", args.run_store_path])
    # Pin an EXPLICIT tool mode so resume preserves the user's isolation choice
    # (a run started with --tool-mode host must not silently become the sandbox
    # default on resume). An implicit default (None) stays unpinned and
    # re-resolves per resume host, mirroring _resolve_tool_mode's own
    # explicit-vs-implicit split.
    if args.tool_mode is not None:
        command.extend(["--tool-mode", args.tool_mode])
    # Same explicit-vs-implicit split for the persona: an explicit --prompt
    # (including --prompt react while prompts.active is set) is pinned; an
    # implicit prompts.active selection re-resolves against the current
    # setting.json on resume.
    if args.prompt is not None:
        command.extend(["--prompt", args.prompt])
    if args.no_memory:
        command.append("--no-memory")
    if args.no_auto_plan:
        command.append("--no-auto-plan")
    if args.no_auto_wake:
        command.append("--no-auto-wake")
    return tuple(command)


if __name__ == "__main__":
    main()
