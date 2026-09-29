from __future__ import annotations

import os
import sys
from contextlib import nullcontext

import pytest

from austere.app.cli import (
    _get_version,
    _load_env_file,
    _resolve_tool_mode,
    _resume_command_base,
    _run,
    _run_store,
    build_parser,
    main,
)
from austere.app.config import resolve_config, resolve_model_name, resolve_reasoning_display, resolve_token_budget
from austere.core.persistence import SQLiteRunStore
from austere.core.prompts.model import PromptProfile


def test_austere_module_entrypoint_exports_cli_main():
    from austere.__main__ import main as module_main

    assert module_main is main


def test_austere_cli_resume_defaults_to_latest():
    args = build_parser().parse_args(["--resume"])

    assert args.resume == "latest"


def test_austere_cli_resume_accepts_run_id():
    args = build_parser().parse_args(["--resume", "run-123"])

    assert args.resume == "run-123"


def test_austere_cli_run_store_defaults_to_sqlite(tmp_path):
    args = build_parser().parse_args(["--run-store-path", str(tmp_path / "runs")])

    store = _run_store(args)

    assert args.run_store == "sqlite"
    assert isinstance(store, SQLiteRunStore)
    assert store.db_path == tmp_path / "runs" / "runs.sqlite3"
    assert _resume_command_base(args) == ("austere", "--run-store-path", str(tmp_path / "runs"))


def test_austere_cli_default_resume_command_uses_implicit_sqlite_backend():
    args = build_parser().parse_args([])

    assert _resume_command_base(args) == ("austere",)


def test_austere_cli_accepts_sqlite_run_store(tmp_path):
    args = build_parser().parse_args(["--run-store", "sqlite", "--run-store-path", str(tmp_path / "runs")])

    store = _run_store(args)

    assert isinstance(store, SQLiteRunStore)
    assert store.db_path == tmp_path / "runs" / "runs.sqlite3"
    assert _resume_command_base(args) == (
        "austere",
        "--run-store-path",
        str(tmp_path / "runs"),
    )


def test_austere_cli_accepts_mcp_config_path():
    args = build_parser().parse_args(["--mcp-config", "mcp.servers.json"])

    assert args.mcp_config == "mcp.servers.json"


def test_austere_cli_tool_mode_defaults_to_unset():
    # None is the sentinel for "no explicit --tool-mode": _resolve_tool_mode then
    # selects the platform-specific default.
    args = build_parser().parse_args([])

    assert args.tool_mode is None
    assert not hasattr(args, "no_mcp")
    assert args.no_memory is False


class _RecordingAdapter:
    def __init__(self):
        self.infos: list[str] = []

    def print_info(self, message: str) -> None:
        self.infos.append(message)


def test_resolve_tool_mode_implicit_defaults_to_host_on_windows(monkeypatch):
    monkeypatch.setattr("austere.app.cli._IS_WINDOWS", True)
    adapter = _RecordingAdapter()

    assert _resolve_tool_mode(None, adapter) == "host"
    assert adapter.infos == []


def test_resolve_tool_mode_implicit_prefers_sandbox_when_backend_available(monkeypatch):
    monkeypatch.setattr("austere.app.cli._IS_WINDOWS", False)
    monkeypatch.setattr(
        "austere.core.tools.implementations.shell.posix.sandbox_backend_available",
        lambda: True,
    )
    adapter = _RecordingAdapter()

    assert _resolve_tool_mode(None, adapter) == "sandbox"
    assert adapter.infos == []


def test_resolve_tool_mode_implicit_degrades_to_host_without_backend(monkeypatch):
    monkeypatch.setattr("austere.app.cli._IS_WINDOWS", False)
    monkeypatch.setattr(
        "austere.core.tools.implementations.shell.posix.sandbox_backend_available",
        lambda: False,
    )
    adapter = _RecordingAdapter()

    assert _resolve_tool_mode(None, adapter) == "host"
    assert len(adapter.infos) == 1
    assert "host mode" in adapter.infos[0]


def test_resolve_tool_mode_explicit_sandbox_passes_through_without_backend(monkeypatch):
    # Explicit --tool-mode sandbox stays fail-closed: no silent degrade, no info
    # line; the deeper configure guard errors downstream.
    monkeypatch.setattr(
        "austere.core.tools.implementations.shell.posix.sandbox_backend_available",
        lambda: False,
    )
    adapter = _RecordingAdapter()

    assert _resolve_tool_mode("sandbox", adapter) == "sandbox"
    assert adapter.infos == []


def test_resolve_tool_mode_explicit_host_passes_through(monkeypatch):
    monkeypatch.setattr(
        "austere.core.tools.implementations.shell.posix.sandbox_backend_available",
        lambda: True,
    )
    adapter = _RecordingAdapter()

    assert _resolve_tool_mode("host", adapter) == "host"
    assert adapter.infos == []


def test_austere_cli_accepts_no_memory_and_preserves_resume_command():
    args = build_parser().parse_args(["--no-memory"])

    assert args.no_memory is True
    assert _resume_command_base(args) == ("austere", "--no-memory")


def test_austere_cli_accepts_no_auto_plan_and_preserves_resume_command():
    defaults = build_parser().parse_args([])
    disabled = build_parser().parse_args(["--no-auto-plan"])

    assert defaults.no_auto_plan is False
    assert disabled.no_auto_plan is True
    assert _resume_command_base(disabled) == ("austere", "--no-auto-plan")


def test_austere_cli_accepts_no_auto_wake_and_preserves_resume_command():
    defaults = build_parser().parse_args([])
    disabled = build_parser().parse_args(["--no-auto-wake"])

    assert defaults.no_auto_wake is False
    assert disabled.no_auto_wake is True
    assert _resume_command_base(disabled) == ("austere", "--no-auto-wake")


def test_resume_command_pins_explicit_host_tool_mode():
    # An explicit --tool-mode host must survive resume so it can't silently
    # become the sandbox default.
    args = build_parser().parse_args(["--tool-mode", "host"])

    assert _resume_command_base(args) == ("austere", "--tool-mode", "host")


def test_resume_command_pins_explicit_sandbox_tool_mode():
    args = build_parser().parse_args(["--tool-mode", "sandbox"])

    assert _resume_command_base(args) == ("austere", "--tool-mode", "sandbox")


def test_resume_command_omits_implicit_tool_mode():
    # No explicit flag => unpinned; resume re-resolves per host.
    args = build_parser().parse_args([])

    assert _resume_command_base(args) == ("austere",)


def test_austere_cli_prompt_defaults_to_unset():
    # Default is None so resolve_prompt_profile can tell "not set on CLI"
    # apart from an explicit preset name (or the explicit 'react' escape
    # hatch) and fall through to setting.json prompts.active.
    args = build_parser().parse_args([])

    assert args.prompt is None


def test_resume_command_pins_explicit_prompt():
    # Same explicit-vs-implicit split as --tool-mode: an explicit persona
    # choice (including 'react' while prompts.active is set) must survive
    # resume; an implicit prompts.active selection stays unpinned.
    named = build_parser().parse_args(["--prompt", "writer"])
    react = build_parser().parse_args(["--prompt", "react"])

    assert _resume_command_base(named) == ("austere", "--prompt", "writer")
    assert _resume_command_base(react) == ("austere", "--prompt", "react")


def test_austere_cli_compact_threshold_defaults_to_unset():
    # Default is None so resolve_runtime_settings can tell "not set on CLI" apart
    # from an explicit value; the resolved default (0.9) is applied downstream.
    args = build_parser().parse_args([])

    assert args.compact_threshold is None


def test_austere_cli_max_steps_is_optional_debug_cap():
    defaults = build_parser().parse_args([])
    capped = build_parser().parse_args(["--max-steps", "250"])

    assert defaults.max_steps is None
    assert capped.max_steps == 250


def test_austere_cli_accepts_legacy_tool_aliases():
    args = build_parser().parse_args(["--mcp-mode", "sandbox", "--mcp-workspace", "/tmp/work"])

    assert args.tool_mode == "sandbox"
    assert args.workspace == "/tmp/work"


def test_austere_cli_loads_dotenv_over_system_env(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "system-value")
    (tmp_path / ".env").write_text("DEEPSEEK_API_KEY=dotenv-value\n", encoding="utf-8")

    _load_env_file()

    assert os.environ["DEEPSEEK_API_KEY"] == "dotenv-value"


def test_austere_cli_rejects_removed_docker_mcp_flag():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--docker-mcp"])


def test_austere_cli_rejects_removed_no_mcp_flag():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--no-mcp"])


def test_austere_cli_rejects_removed_trust_flag():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--trust"])


def test_austere_cli_model_default_is_provider_specific():
    args = build_parser().parse_args(["--provider", "openrouter"])

    assert args.model is None
    assert resolve_model_name(args.provider, args.model) == "openai/gpt-5.4-mini"


def test_austere_cli_token_budget_default_is_provider_specific():
    deepseek = build_parser().parse_args(["--provider", "deepseek"])
    openrouter = build_parser().parse_args(["--provider", "openrouter"])

    assert deepseek.token_budget is None
    assert openrouter.token_budget is None
    assert resolve_token_budget(deepseek.provider, deepseek.token_budget) == 1_000_000
    assert resolve_token_budget(openrouter.provider, openrouter.token_budget) == 200_000


def test_austere_cli_token_budget_explicit_value_wins():
    args = build_parser().parse_args(["--provider", "deepseek", "--token-budget", "32000"])

    assert resolve_token_budget(args.provider, args.token_budget) == 32_000


def test_provider_specific_default_models():
    assert resolve_model_name("deepseek", None) == "deepseek-v4-pro"
    assert resolve_model_name("openrouter", None) == "openai/gpt-5.4-mini"


@pytest.mark.parametrize("provider", ["local", "anthropic", "openai"])
def test_removed_builtin_providers_are_rejected(provider):
    with pytest.raises(ValueError, match="Unknown provider"):
        resolve_model_name(provider, None)


@pytest.fixture
def deepseek_env(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.delenv("DEEPSEEK_THINKING_TYPE", raising=False)
    monkeypatch.delenv("DEEPSEEK_REASONING_EFFORT", raising=False)


@pytest.fixture
def openrouter_env(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.delenv("OPENROUTER_REASONING_EFFORT", raising=False)


@pytest.fixture
def openai_env(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.delenv("OPENAI_REASONING_EFFORT", raising=False)


@pytest.fixture
def anthropic_env(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.delenv("ANTHROPIC_EFFORT", raising=False)
    monkeypatch.delenv("ANTHROPIC_THINKING_TYPE", raising=False)


def test_deepseek_default_enables_thinking_with_high_effort(deepseek_env):
    config = resolve_config("deepseek", None)

    assert config["extra_body"] == {"thinking": {"type": "enabled"}}
    assert config["reasoning_effort"] == "high"
    assert resolve_reasoning_display(config) == "high"


def test_openrouter_default_uses_medium_reasoning_effort(openrouter_env):
    config = resolve_config("openrouter", None)

    assert config["extra_body"] == {"reasoning": {"effort": "medium"}}
    assert resolve_reasoning_display(config) == "medium"


@pytest.mark.parametrize(
    "llm_config, expected",
    [
        ({"reasoning_effort": "high"}, "high"),
        ({"extra_body": {"reasoning": {"effort": "low"}}}, "low"),
        ({"output_config": {"effort": "max"}}, "max"),
        ({"extra_body": {"thinking": {"type": "disabled"}}}, "none"),
        ({"thinking": {"type": "disabled"}}, "none"),
        ({}, "default"),
    ],
)
def test_resolve_reasoning_display_reads_resolved_config(llm_config, expected):
    # Display logic is provider-agnostic and reads the resolved llm_config,
    # regardless of whether values came from setting.json params or defaults.
    assert resolve_reasoning_display(llm_config) == expected


class TestVersionFlag:
    """Tests for --version."""

    def test_version_flag_exits_cleanly(self):
        """--version should trigger SystemExit(0) via argparse action='version'."""
        parser = build_parser()
        with pytest.raises(SystemExit) as exc_info:
            parser.parse_args(["--version"])
        assert exc_info.value.code == 0

    def test_version_in_help_output(self):
        """--help should mention --version."""
        parser = build_parser()
        help_text = parser.format_help()
        assert "--version" in help_text

    def test_get_version_returns_string(self):
        """_get_version should return a non-empty string."""
        ver = _get_version()
        assert isinstance(ver, str)
        assert len(ver) > 0


def test_austere_cli_sandbox_writable_defaults_to_unset():
    args = build_parser().parse_args([])
    assert args.sandbox_writable is None


def test_austere_cli_sandbox_writable_parses_comma_separated():
    args = build_parser().parse_args(["--sandbox-writable", "~/.gradle, /opt/cache"])
    assert args.sandbox_writable == "~/.gradle, /opt/cache"
    parsed = [p.strip() for p in args.sandbox_writable.split(",") if p.strip()]
    assert parsed == ["~/.gradle", "/opt/cache"]


def test_austere_cli_sandbox_writable_empty_value_clears_file_config():
    # An explicit empty value stays distinguishable from "not passed": it
    # parses to [] and clears setting.json's sandbox.writable (whole-list
    # override).
    args = build_parser().parse_args(["--sandbox-writable", ""])
    assert args.sandbox_writable == ""
    parsed = [p.strip() for p in args.sandbox_writable.split(",") if p.strip()]
    assert parsed == []


# ── _run assembly: --prompt / prompts.active → AgentRuntimeV2 ─────────────────
# The only _run-level lock in the suite: every link of the persona chain is
# unit-tested elsewhere (parser, resolve_prompt_profile, the runtime
# constructor), but a dropped wiring line would silently fall back to the
# react persona — only driving _run itself can catch that. The capturing fake
# aborts at the AgentRuntimeV2 construction point, before the TUI adapter
# session, the REPL, or any store is touched.


class _RuntimeCaptured(Exception):
    def __init__(self, kwargs):
        super().__init__("runtime constructed")
        self.kwargs = kwargs


class _NullAdapter:
    @property
    def interactive(self):
        return sys.stdin.isatty() and sys.stdout.isatty()

    def output_session(self):
        return nullcontext()

    def __init__(self, _policy):
        self.infos = []

    def print_info(self, message):
        self.infos.append(message)


def _patch_run_assembly(monkeypatch, tmp_path, settings_data):
    import json

    from austere.app import cli as cli_mod
    from austere.app.settings_file import load_settings as real_load_settings

    settings_path = tmp_path / "setting.json"
    settings_path.write_text(json.dumps(settings_data), encoding="utf-8")

    def _capture_runtime(**kwargs):
        raise _RuntimeCaptured(kwargs)

    # _run resolves the provider config before it gets to prompt assembly, so
    # the key has to be present or these tests would only pass on a machine
    # that happens to export the real one.
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setattr(cli_mod, "load_settings", lambda: real_load_settings(settings_path))
    monkeypatch.setattr(cli_mod, "TerminalAdapter", _NullAdapter)
    monkeypatch.setattr(cli_mod, "AgentRuntimeV2", _capture_runtime)


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["0", "-1", "2", "nan", "inf", "-inf"])
async def test_run_rejects_invalid_compact_threshold_before_runtime(monkeypatch, tmp_path, value):
    _patch_run_assembly(monkeypatch, tmp_path, {})
    args = build_parser().parse_args(["--tool-mode", "host", f"--compact-threshold={value}"])
    with pytest.raises(ValueError, match="compact_threshold"):
        await _run(args, workspace=[str(tmp_path)], env_allow=None)


@pytest.mark.asyncio
@pytest.mark.parametrize("fixed", [False, True])
async def test_run_keeps_cli_knobs_on_main_and_spawns_from_model_settings(monkeypatch, tmp_path, fixed):
    from austere.app import factory
    from austere.core.llm import StreamChunk
    from austere.core.llm.chat_completions_compatible import ChatCompletionsCompatibleLLM
    from austere.core.tools.implementations.subagent import SubagentRequest

    settings_data = {
        "providers": {
            "deepseek": {
                "type": "chat_completions",
                "base_url": "https://example.invalid/v1",
                "api_key_env": "DEEPSEEK_API_KEY",
                "defaults": {"max_steps": 30, "compact_threshold": 0.75},
                "models": {
                    "main": {
                        "model_name": "main-model",
                        "token_budget": 250_000,
                        "capabilities": {"context_window": 200_000},
                    },
                    "small": {
                        "model_name": "small-model",
                        "token_budget": 180_000,
                        "capabilities": {"context_window": 120_000},
                    },
                },
            }
        },
        "subagent": {"provider": "deepseek", "model": "small"} if fixed else {},
    }
    _patch_run_assembly(monkeypatch, tmp_path, settings_data)
    args = build_parser().parse_args(
        [
            "--tool-mode",
            "host",
            "--model",
            "main",
            "--token-budget",
            "80000",
            "--compact-threshold",
            "0.5",
            "--max-steps",
            "9",
        ]
    )
    with pytest.raises(_RuntimeCaptured) as captured:
        await _run(args, workspace=[str(tmp_path)], env_allow=None)
    main_config = captured.value.kwargs
    assert main_config["llm_config"]["model_name"] == "main-model"
    assert (main_config["token_budget"], main_config["compact_threshold"], main_config["max_auto_steps"]) == (
        80_000,
        0.5,
        9,
    )

    children = []
    assemble = factory._build_headless_runtime

    def capture_child(config, *, settings):
        child = assemble(config, settings=settings)
        children.append(child)
        return child

    async def generate(self, messages, tools=None, **kwargs):
        yield StreamChunk(delta_type="text", text="done")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    monkeypatch.setattr(factory, "_build_headless_runtime", capture_child)
    monkeypatch.setattr(ChatCompletionsCompatibleLLM, "generate_stream", generate)
    result = await main_config["subagent_executor"](
        SubagentRequest(task="check configuration", expected_output="one sentence")
    )
    assert result.status == "completed"
    [child] = children
    assert child.llm_config["provider"] == "chat_completions"
    assert child.llm_config["model_name"] == ("small-model" if fixed else "main-model")
    assert child.token_budget == (120_000 if fixed else 200_000)
    assert child.compact_threshold == 0.75
    assert child.max_auto_steps == 30


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tty,output_tty,no_wake,enabled",
    [
        (True, True, False, True),
        (True, True, True, False),
        (False, True, False, False),
        (True, False, False, False),
    ],
)
async def test_run_gates_reminder_tools_on_tty_and_auto_wake(monkeypatch, tmp_path, tty, output_tty, no_wake, enabled):
    import sys
    from types import SimpleNamespace

    _patch_run_assembly(monkeypatch, tmp_path, {})
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: tty))
    monkeypatch.setattr(sys.stdout, "isatty", lambda: output_tty)
    argv = ["--tool-mode", "host", "--run-store", "memory"]
    if no_wake:
        argv.append("--no-auto-wake")
    with pytest.raises(_RuntimeCaptured) as captured:
        await _run(build_parser().parse_args(argv), workspace=[str(tmp_path)], env_allow=None)
    assert captured.value.kwargs["reminder_tools"] is enabled


async def _captured_prompt_profile(argv, tmp_path):
    args = build_parser().parse_args(["--tool-mode", "host", "--run-store", "memory", *argv])
    with pytest.raises(_RuntimeCaptured) as excinfo:
        await _run(args, workspace=[str(tmp_path)], env_allow=None, sandbox_writable=None)
    return excinfo.value.kwargs["prompt_profile"]


@pytest.mark.asyncio
async def test_run_assembles_custom_prompt_profile_from_cli_and_active(monkeypatch, tmp_path):
    prompt_file = tmp_path / "writer.md"
    prompt_file.write_text("You are a careful technical writer.", encoding="utf-8")
    _patch_run_assembly(
        monkeypatch,
        tmp_path,
        {"prompts": {"active": "writer", "presets": {"writer": str(prompt_file)}}},
    )

    explicit = await _captured_prompt_profile(["--prompt", "writer"], tmp_path)
    implicit = await _captured_prompt_profile([], tmp_path)
    escape = await _captured_prompt_profile(["--prompt", "react"], tmp_path)

    # --prompt writer and the implicit prompts.active both land the resolved
    # custom profile in the runtime; --prompt react overrides active back to
    # the built-in persona literal.
    assert isinstance(explicit, PromptProfile)
    assert explicit.name == "writer"
    assert explicit.layers[1].content == "You are a careful technical writer."
    assert isinstance(implicit, PromptProfile)
    assert implicit.name == "writer"
    assert escape == "react"


@pytest.mark.asyncio
async def test_run_assembles_shipped_presets_without_file_mappings(monkeypatch, tmp_path):
    _patch_run_assembly(monkeypatch, tmp_path, {"prompts": {"active": "intelligence"}})
    assert (await _captured_prompt_profile([], tmp_path)).name == "intelligence"
    assert (await _captured_prompt_profile(["--prompt", "security"], tmp_path)).name == "security"
    assert await _captured_prompt_profile(["--prompt", "react"], tmp_path) == "react"


@pytest.mark.asyncio
async def test_run_fails_closed_before_runtime_on_bad_preset(monkeypatch, tmp_path):
    # The ValueError escapes _run before the runtime is constructed; main()
    # turns exactly this into the [FATAL] stderr line + SystemExit(1).
    empty_file = tmp_path / "empty.md"
    empty_file.write_text("   \n", encoding="utf-8")
    _patch_run_assembly(
        monkeypatch,
        tmp_path,
        {
            "prompts": {
                "presets": {
                    "missing": str(tmp_path / "absent.md"),
                    "empty": str(empty_file),
                }
            }
        },
    )

    for argv, match in ((["--prompt", "missing"], "does not exist"), (["--prompt", "empty"], "empty")):
        args = build_parser().parse_args(["--tool-mode", "host", "--run-store", "memory", *argv])
        with pytest.raises(ValueError, match=match):
            await _run(args, workspace=[str(tmp_path)], env_allow=None, sandbox_writable=None)
