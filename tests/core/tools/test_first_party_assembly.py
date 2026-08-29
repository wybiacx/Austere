from __future__ import annotations

import os

import pytest

from austere.core.tools.assembly.first_party import FirstPartyToolConfig, build_first_party_provider
from austere.core.tools.contracts.provider import OutputPersistenceKind, ToolCategory
from austere.core.tools.implementations.builtins import ALL_BUILTIN_TOOL_NAMES
from austere.core.tools.implementations.shell.background import MAX_WAIT_SECONDS
from austere.core.tools.implementations.user_question import (
    ASK_USER_QUESTION_TOOL,
)
from austere.core.tools.providers import (
    RiskLevel,
)


def test_first_party_provider_exposes_safe_filesystem_and_execution_tools(tmp_path):
    provider = build_first_party_provider(FirstPartyToolConfig(tool_mode="host", workspace=[str(tmp_path)]))
    definitions = {definition.name: definition for definition in provider.list()}
    execution_tool = "shell" if os.name == "nt" else "bash"
    output_tool = "shell_output" if os.name == "nt" else "bash_output"
    kill_tool = "shell_kill" if os.name == "nt" else "bash_kill"

    assert not (ALL_BUILTIN_TOOL_NAMES & set(definitions))
    assert definitions[ASK_USER_QUESTION_TOOL].risk == RiskLevel.USER_INPUT
    assert "answers" not in definitions[ASK_USER_QUESTION_TOOL].schema["properties"]
    assert definitions["web_search"].risk == RiskLevel.NETWORK
    assert definitions["web_search"].category == ToolCategory.WEB
    assert definitions["web_search"].output_handling.persistence == OutputPersistenceKind.INLINE
    assert definitions["web_fetch"].risk == RiskLevel.NETWORK
    assert definitions["web_fetch"].category == ToolCategory.WEB
    assert definitions["web_fetch"].output_handling.persistence == OutputPersistenceKind.WEB_FETCH
    assert definitions["read_file"].risk == RiskLevel.READS_FS
    assert definitions["read_file"].category == ToolCategory.FILESYSTEM
    assert definitions["write_file"].risk == RiskLevel.WRITES_FS
    assert definitions["write_file"].category == ToolCategory.FILESYSTEM
    assert definitions["update_file"].risk == RiskLevel.WRITES_FS
    assert definitions[execution_tool].risk == RiskLevel.RUNS_CODE
    assert definitions[execution_tool].category == ToolCategory.EXECUTION
    assert definitions[execution_tool].output_handling.persistence == OutputPersistenceKind.FOREGROUND
    assert definitions[output_tool].risk == RiskLevel.READS_FS
    assert definitions[output_tool].planning.available is False
    assert definitions[output_tool].category == ToolCategory.EXECUTION
    assert definitions[output_tool].output_handling.persistence == OutputPersistenceKind.BACKGROUND
    assert definitions[kill_tool].risk == RiskLevel.MANAGES_PROCESS
    assert definitions[kill_tool].planning.available is False
    assert definitions[kill_tool].category == ToolCategory.EXECUTION
    assert definitions["git_status"].category == ToolCategory.GIT
    assert definitions[ASK_USER_QUESTION_TOOL].category == ToolCategory.USER_QUESTION
    assert "tool-managed working directory" in definitions[execution_tool].description

    execution_parameters = definitions[execution_tool].schema["properties"]
    command_description = execution_parameters["command"]["description"]
    explanation_description = execution_parameters["explanation"]["description"]
    background_description = execution_parameters["run_in_background"]["description"]
    timeout_description = execution_parameters["timeout"]["description"]
    assert "sandbox" not in execution_parameters
    assert "tool-managed working directory" in command_description
    assert "Use paths relative" in command_description
    assert "Avoid newline-separated commands" in command_description
    assert "Quote paths that contain spaces" in command_description
    assert "Verify parent directories" in command_description
    assert "use the run_in_background parameter instead" in command_description
    assert "without cd" not in command_description
    assert "./benchmark" not in command_description
    assert ".\\benchmark.exe" not in command_description
    assert "active-voice" in explanation_description
    assert "same language" in explanation_description
    assert "user's latest request" in explanation_description
    assert "important context or risk" in explanation_description
    assert "do not use shell-level backgrounding inside the command" in background_description
    assert "notified automatically when the task exits" in background_description
    assert "do not poll" in background_description
    # Backgrounding is decision-gated, not category-triggered: the default for a
    # result-dependent command is foreground with a sufficient timeout.
    assert "only when you do not need the command to finish" in background_description
    assert "Prefer a generous foreground timeout" in timeout_description
    if os.name == "nt":
        assert "shell_output" in background_description
        assert "shell_kill" in background_description
        assert "bash_output" not in background_description
        assert "bash_kill" not in background_description
    else:
        assert "bash_output" in background_description
        assert "bash_kill" in background_description
        assert "shell_output" not in background_description
        assert "shell_kill" not in background_description

    # The background reader can block once for a task's result; the cap is what
    # bounds the uncancellable wait.
    output_parameters = definitions[output_tool].schema["properties"]
    wait_parameter = output_parameters["wait"]
    assert wait_parameter["default"] == 0
    assert wait_parameter["minimum"] == 0
    assert wait_parameter["maximum"] == MAX_WAIT_SECONDS
    assert "do not chain waits" in wait_parameter["description"]
    assert "wait" not in definitions[kill_tool].schema["properties"]

    search_tool = "rg" if "rg" in definitions else "grep"
    search_parameters = definitions[search_tool].schema["properties"]
    assert "max_file_size" not in search_parameters

    list_directory_path = definitions["list_directory"].schema["properties"]["path"]["description"]
    assert "Absolute path" in list_directory_path
    assert "directory" in list_directory_path


@pytest.mark.skipif(os.name == "nt", reason="POSIX bash schema test")
def test_first_party_sandbox_provider_exposes_bash_escape_schema(monkeypatch, tmp_path):
    import austere.core.tools.implementations.shell.posix as bash_server

    # Provider construction only checks that a backend exists; this test inspects
    # the schema and never executes a command through the placeholder.
    monkeypatch.setattr(bash_server, "_SANDBOX_BACKEND", object())
    provider = build_first_party_provider(FirstPartyToolConfig(tool_mode="sandbox", workspace=[str(tmp_path)]))
    bash_definition = next(definition for definition in provider.list() if definition.name == "bash")

    sandbox = bash_definition.schema["properties"]["sandbox"]
    assert sandbox["type"] == "boolean"
    assert sandbox["default"] is True
    assert "sandbox" not in bash_definition.schema["required"]
    assert "genuinely requires host access" in sandbox["description"]
    assert "requires human approval" in sandbox["description"]
    assert "sandbox-compatible alternative" in sandbox["description"]
    assert "user explicitly asked" not in sandbox["description"]
    assert "never set it on your own initiative" not in sandbox["description"]


@pytest.mark.asyncio
async def test_first_party_filesystem_providers_keep_independent_workspaces(tmp_path):
    first_root = tmp_path / "first"
    second_root = tmp_path / "second"
    first_root.mkdir()
    second_root.mkdir()
    first = build_first_party_provider(FirstPartyToolConfig(tool_mode="host", workspace=[str(first_root)]))
    second = build_first_party_provider(FirstPartyToolConfig(tool_mode="host", workspace=[str(second_root)]))

    await first.invoke("write_file", {"file_path": str(first_root / "note.txt"), "content": "first"})
    await second.invoke("write_file", {"file_path": str(second_root / "note.txt"), "content": "second"})

    first_result = await first.invoke("read_file", {"file_path": str(first_root / "note.txt")})
    second_result = await second.invoke("read_file", {"file_path": str(second_root / "note.txt")})

    assert "first" in first_result.text
    assert "second" not in first_result.text
    assert "second" in second_result.text
    assert "first" not in second_result.text


@pytest.mark.asyncio
async def test_first_party_config_threads_vision_capability_to_read_file(tmp_path):
    png = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0d" + b"IHDR" + (2).to_bytes(4, "big") + (3).to_bytes(4, "big")
    (tmp_path / "shot.png").write_bytes(png)

    provider = build_first_party_provider(
        FirstPartyToolConfig(tool_mode="host", workspace=[str(tmp_path)], vision_capability=lambda: True)
    )
    result = await provider.invoke("read_file", {"file_path": "shot.png"})
    assert result.artifacts and result.artifacts[0].kind == "image"

    # Subagent runtimes leave the field unset: read_file never attaches images.
    unset = build_first_party_provider(FirstPartyToolConfig(tool_mode="host", workspace=[str(tmp_path)]))
    fallback = await unset.invoke("read_file", {"file_path": "shot.png"})
    assert not fallback.artifacts
