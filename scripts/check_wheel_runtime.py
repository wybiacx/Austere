from __future__ import annotations

import importlib
import io
import json
import sys
from contextlib import redirect_stdout
from importlib.machinery import EXTENSION_SUFFIXES
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from unittest.mock import patch


def main() -> int:
    try:
        model_selection = _compiled_module("austere.app.model_selection")
        tool_output = _compiled_module("austere.tui.stream.tool_output")
        _check_model_selection(model_selection)
        _check_tool_output(tool_output)
        _compiled_module("austere.core.prompts.presets")
        _check_prompt_presets(_compiled_module("austere.app.config"))
    except Exception as exc:
        print(f"wheel runtime check failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print("wheel runtime checks passed (model selection, tool output, and prompt presets)")
    return 0


def _compiled_module(name: str) -> ModuleType:
    module = importlib.import_module(name)
    origin = module.__file__ or ""
    # Running from the checkout must not silently validate Python instead of the wheel.
    if not any(origin.endswith(suffix) for suffix in EXTENSION_SUFFIXES):
        raise RuntimeError(f"expected a compiled extension for {name}, loaded {origin!r}")
    return module


def _check_model_selection(module: ModuleType) -> None:
    from austere.app.settings_file import ModelEntry, ProviderEntry, Settings

    flash = ModelEntry(alias="flash", model_name="deepseek-v4-flash")
    settings = Settings(
        providers={
            "primary": ProviderEntry(
                alias="primary",
                type="chat_completions",
                models={
                    "flash": flash,
                    "disabled": ModelEntry(alias="disabled", model_name="hidden", enabled=False),
                },
            ),
            "secondary": ProviderEntry(
                alias="secondary",
                type="chat_completions",
                models={"pro": ModelEntry(alias="pro", model_name="deepseek-v4-pro")},
            ),
            "disabled": ProviderEntry(
                alias="disabled", type="chat_completions", enabled=False, models={"flash": flash}
            ),
        }
    )
    expected = (
        module.ModelChoice("primary", "flash", "deepseek-v4-flash"),
        module.ModelChoice("secondary", "pro", "deepseek-v4-pro"),
    )
    configured = module.ModelSelection(settings=settings, provider="primary", model="flash")
    _require(configured.current == expected[0], "configured initial model changed")
    _require(configured.candidates() == expected, "configured candidates or disabled-entry filtering changed")

    builtin = module.ModelSelection(settings=settings, provider="deepseek", model="deepseek-v4-flash")
    builtin_choice = module.ModelChoice("deepseek", "deepseek-v4-flash", "deepseek-v4-flash")
    _require(builtin.current == builtin_choice, "built-in selection with settings changed")
    _require(
        builtin.candidates() == (*expected, builtin_choice), "built-in selection was lost from configured candidates"
    )

    no_file = module.ModelSelection(settings=None, provider="deepseek", model="deepseek-v4-flash")
    _require(no_file.current == builtin_choice, "built-in selection without settings changed")
    _require(builtin_choice in no_file.candidates(), "built-in selection was lost without settings")


def _check_tool_output(module: ModuleType) -> None:
    from rich.text import Text

    for latest in (False, True):
        for ok in (False, True):
            head = module._tool_output_head("bash", latest=latest, ok=ok, status="error", extra="runtime-check")
            _require(isinstance(head, Text), "tool output header is not Text")
            text = head.plain
            _require("Bash" in text and "output" in text, "tool output header lost its label")
            _require(("latest 4 lines" in text) == latest, "tool output header lost its latest-lines label")
            _require(("error" in text) == (not ok), "tool output header lost its failure status")
            _require("runtime-check" in text, "tool output header lost its extra information")


def _check_prompt_presets(module: ModuleType) -> None:
    from austere.app import cli
    from austere.app.settings_file import load_settings
    from austere.core.prompts.profiles import contract_layer_violations

    for name in ("security", "intelligence"):
        profile = module.resolve_prompt_profile(name, None)
        _require(profile.name == name, f"shipped preset {name} was not selected")
        _require(bool(profile.layers[1].content.strip()), f"shipped preset {name} is empty")
        _require(not contract_layer_violations(profile), f"shipped preset {name} lost its framework contracts")
        _require(Path(profile.layers[1].source).is_file(), f"shipped preset {name} resource is missing")

    with TemporaryDirectory(prefix="austere-prompts-") as directory:
        path = Path(directory) / "setting.json"
        path.write_text(json.dumps({"prompts": {"active": "intelligence"}}), encoding="utf-8")
        settings = load_settings(path)
        _require(module.resolve_prompt_profile(None, settings).name == "intelligence", "built-in active failed")
        _require(module.resolve_prompt_profile("react", settings) is None, "react escape hatch failed")
        output = io.StringIO()
        with (
            patch.object(cli, "load_settings", return_value=settings),
            patch.object(cli, "_load_env_file", side_effect=AssertionError("listing loaded environment")),
            patch.object(cli, "_run", side_effect=AssertionError("listing started runtime")),
            patch.object(sys, "argv", ["austere", "--list-prompts"]),
            redirect_stdout(output),
        ):
            cli.main()
        text = output.getvalue()
        _require("intelligence\tbuiltin\t*" in text, "listing lost the active shipped preset")
        _require("security\tbuiltin" in text and "react\tbuiltin" in text, "listing lost main-surface choices")


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


if __name__ == "__main__":
    raise SystemExit(main())
