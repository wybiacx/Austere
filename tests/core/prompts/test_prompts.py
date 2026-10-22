from __future__ import annotations

import os
import re

import pytest

from austere.app.config import ROLE_PROMPT as APP_ROLE_PROMPT
from austere.core.context.token_counter import TiktokenCounter
from austere.core.instructions import resolve_instructions, runtime_instruction_sources
from austere.core.prompts.assembler import PromptAssembler
from austere.core.prompts.catalog import (
    AUSTERE_IDENTITY_PROMPT,
    COMPACT_TASK_MESSAGE,
    EXPLORER_BOUNDARIES_PROMPT,
    EXPLORER_IDENTITY_PROMPT,
    EXPLORER_METHOD_PROMPT,
    EXPLORER_REPORTING_PROMPT,
    EXPLORER_SAFETY_PROMPT,
    REACT_COMMUNICATION_PROMPT,
    REACT_DELIVERY_PROMPT,
    REACT_ENGINEERING_WORKFLOW_PROMPT,
    REACT_IDENTITY_PROMPT,
    REACT_PRINCIPLES_PROMPT,
    REACT_SAFETY_PROMPT,
    REACT_TOOL_USE_PROMPT,
    REACT_TURN_ENDING_PROMPT,
    ROLE_PROMPT,
    RUNTIME_REMINDER_CONTRACT_PROMPT,
    TRUTH_AND_CONTEXT_PROMPT,
)
from austere.core.prompts.model import PromptLayer, PromptProfile
from austere.core.prompts.profiles import explorer_profile, react_profile
from austere.core.tools.assembly import first_party_tool_instruction_sources
from austere.core.tools.implementations.filesystem import (
    filesystem_read_instruction,
    filesystem_write_instruction,
)
from austere.core.tools.implementations.git import git_tools_instruction
from austere.core.tools.implementations.plan_mode import plan_mode_tool_instruction
from austere.core.tools.implementations.shell import shell_execution_instruction
from austere.core.tools.implementations.subagent import subagent_tool_instruction
from austere.core.tools.implementations.user_question import ask_user_question_instruction
from austere.core.tools.implementations.web import web_tools_instruction
from scripts.prompt_inventory import EXPLORER_TOOL_NAMES, REACT_TOOL_NAMES, build_inventory
from tests.helpers.llm_messages import llm_text


def test_tool_instruction_sources_keep_stable_names_and_priorities():
    # Priority decides where each tool instruction lands in the assembled
    # prompt, so it is a contract; the guidance wording inside them is not.
    # Entry guidance shares the stable tool-guidance priority band.
    sources = [
        filesystem_read_instruction(),
        git_tools_instruction(),
        plan_mode_tool_instruction(),
        shell_execution_instruction(),
        web_tools_instruction(),
        ask_user_question_instruction(),
        filesystem_write_instruction(),
        subagent_tool_instruction(),
    ]

    assert [(source.name, source.priority) for source in sources] == [
        ("filesystem_read", 58),
        ("git_tools", 59),
        ("plan_mode_tool", 61),
        ("shell_execution", 61),
        ("web_tools", 62),
        ("ask_user_question", 63),
        ("filesystem_write", 64),
        ("subagent_tool", 65),
    ]


def test_tool_guidance_families_anchor_on_any_member_name():
    # An allow_names selection can subset a family (rg without read_file,
    # git_diff without git_status); the family's guidance must still follow
    # the surviving tools.
    sources = first_party_tool_instruction_sources({"rg", "git_diff"})
    assert [source.name for source in sources] == ["filesystem_read", "git_tools"]


def test_read_git_guidance_render_only_listed_family_members(monkeypatch):
    # Per-name rendering: guidance never claims a family member the
    # selection removed.
    import austere.core.tools.implementations.filesystem.common as fs_common

    monkeypatch.setattr(fs_common, "_RG_PATH", "/usr/bin/rg")
    contents = {s.name: s.content for s in first_party_tool_instruction_sources({"read_file", "git_diff"})}

    read_content = contents["filesystem_read"]
    assert "read_file" in read_content
    # Word-boundary matching: a bare substring check on short names ("rg")
    # would fire on ordinary words (large, target) and ban them from the
    # guidance wording.
    for absent in ("list_directory", "find_files", "rg", "file_info"):
        assert not re.search(rf"\b{absent}\b", read_content)

    git_content = contents["git_tools"]
    assert "git_diff" in git_content
    for absent in ("git_status", "git_log", "git_show", "git_refs"):
        assert absent not in git_content


def test_read_git_guidance_drop_shell_wording_without_execution_tools():
    # Execution-less surfaces (plan mode, the explorer subagent) must not be
    # pointed at bash/shell fallbacks or approval/sandbox machinery.
    no_exec = {s.name: s.content for s in first_party_tool_instruction_sources({"read_file", "git_status"})}
    assert set(no_exec) == {"filesystem_read", "git_tools"}
    for content in no_exec.values():
        lowered = content.lower()
        assert "bash" not in lowered
        assert "shell" not in lowered
        assert "sandbox" not in lowered
        assert "approval" not in lowered
    # With an execution tool listed, the shell-aware variants return.
    with_exec = {s.name: s.content for s in first_party_tool_instruction_sources({"read_file", "git_status", "bash"})}
    assert "bash/shell" in with_exec["git_tools"]
    assert "bash/shell" in with_exec["filesystem_read"]


def test_git_guidance_mentions_scouting_params_per_name():
    # Context-economy bullets follow their tools: include_body with git_log,
    # stat=true with git_diff/git_show, never naming an unlisted member.
    def git_content(names):
        return {s.name: s.content for s in first_party_tool_instruction_sources(names)}["git_tools"]

    log_only = git_content({"git_log"})
    assert "include_body" in log_only
    assert "git_show" not in log_only
    assert "stat=true" not in log_only

    log_and_show = git_content({"git_log", "git_show"})
    assert "include_body" in log_and_show
    assert "git_show" in log_and_show

    diff_only = git_content({"git_diff"})
    assert "stat=true" in diff_only
    assert "include_body" not in diff_only
    for absent in ("git_status", "git_log", "git_show", "git_refs"):
        assert absent not in diff_only


def test_prompt_profile_layer_order_is_stable_by_priority_then_definition_order():
    profile = PromptProfile(
        name="ordered",
        layers=(
            PromptLayer(name="second", role="user", content="second", priority=10),
            PromptLayer(name="first", role="system", content="first", priority=0),
            PromptLayer(name="third-a", role="user", content="third a", priority=20),
            PromptLayer(name="third-b", role="user", content="third b", priority=20),
        ),
    )

    names = [layer.name for layer in PromptAssembler(profile).ordered_layers()]

    assert names == ["first", "second", "third-a", "third-b"]


def test_react_profile_renders_single_role_system_message():
    messages = PromptAssembler(react_profile()).render_profile_messages()

    assert [(message.role, llm_text(message)) for message in messages] == [("system", ROLE_PROMPT)]
    assert APP_ROLE_PROMPT == ROLE_PROMPT


@pytest.mark.parametrize(
    ("rg_path", "search_tool"),
    [("/usr/bin/rg", "rg"), (None, "grep")],
    ids=["rg", "grep"],
)
def test_filesystem_read_instruction_names_the_registered_search_tool(monkeypatch, rg_path, search_tool):
    import austere.core.tools.implementations.filesystem.common as fs_common

    monkeypatch.setattr(fs_common, "_RG_PATH", rg_path)
    content = filesystem_read_instruction().content

    # The instruction must name whichever search tool was actually registered.
    other = "grep" if search_tool == "rg" else "rg"
    assert f"the `{search_tool}` tool" in content
    assert f"the `{other}` tool" not in content


def test_filesystem_read_guidance_scopes_searches_per_listed_tool(monkeypatch):
    # The scoping bullet renders per listed tool (capability honesty): each
    # parameter is claimed only alongside the tool that actually has it.
    import austere.core.tools.implementations.filesystem.common as fs_common

    monkeypatch.setattr(fs_common, "_RG_PATH", "/usr/bin/rg")

    def read_content(names):
        # Whitespace-normalized: wrap_bullet may split a parameter list across a line break.
        content = {s.name: s.content for s in first_party_tool_instruction_sources(names)}["filesystem_read"]
        return " ".join(content.split())

    full = read_content({"read_file", "find_files", "rg", "bash"})
    assert "find_files (include, max_results)" in full
    assert "rg (glob, max_matches)" in full

    find_only = read_content({"read_file", "find_files"})
    assert "find_files (include, max_results)" in find_only
    assert "max_matches" not in find_only

    search_only = read_content({"rg"})
    assert "rg (glob, max_matches)" in search_only
    assert "find_files" not in search_only

    neither = read_content({"read_file"})
    assert "max_results" not in neither
    assert "max_matches" not in neither

    # The pure-Python fallback filters with include, not glob.
    monkeypatch.setattr(fs_common, "_RG_PATH", None)
    grep_variant = read_content({"grep"})
    assert "grep (include, max_matches)" in grep_variant
    assert "glob" not in grep_variant


def test_filesystem_read_fallback_and_incomplete_coverage_bullets(monkeypatch):
    # Check tool/parameter markers and capability gating, not prose wording.
    import austere.core.tools.implementations.filesystem.common as fs_common

    def read_content(names):
        content = {s.name: s.content for s in first_party_tool_instruction_sources(names)}["filesystem_read"]
        return " ".join(content.split())

    monkeypatch.setattr(fs_common, "_RG_PATH", "/usr/bin/rg")
    full = read_content({"read_file", "find_files", "rg", "bash"})
    assert "`rg -l` / `rg -c`" in full
    assert "[text truncated]" in full
    assert "`N:`" in full and "`N-`" in full and "`--`" in full
    assert "skipped-file warnings" not in full
    assert "read_file (offset/limit)" in full
    assert "For text search over ordinary files" in full
    assert "both normal choices" in full
    assert "where available" not in full
    assert "delegation" not in full
    assert "never austere:// URIs" in full

    search_and_bash = read_content({"rg", "bash"})
    assert "`rg -l` / `rg -c`" in search_and_bash
    assert "[text truncated]" in search_and_bash
    assert "read_file" not in search_and_bash
    assert "find_files" not in search_and_bash

    no_exec = read_content({"read_file", "rg"})
    assert "[text truncated]" in no_exec
    assert "both normal choices" not in no_exec
    assert "read_file (offset/limit)" in no_exec
    assert "bash" not in no_exec.lower()
    assert "shell" not in no_exec.lower()
    assert "`rg -l`" not in no_exec

    mismatched = read_content({"grep", "bash"})
    assert "[text truncated]" not in mismatched
    assert "`rg -l`" not in mismatched
    assert "`grep -rl`" not in mismatched

    monkeypatch.setattr(fs_common, "_RG_PATH", None)
    grep_variant = read_content({"read_file", "grep", "bash"})
    assert "[text truncated]" in grep_variant
    assert "skipped-file warnings" in grep_variant
    assert "both normal choices" in grep_variant
    assert "where available" in grep_variant
    assert "skipped_too_large_files" not in grep_variant
    assert "truncated=true" not in grep_variant
    assert "`grep -rl` / `grep -c`" in grep_variant
    assert not re.search(r"\brg\b", grep_variant)


@pytest.mark.parametrize("search_tool", ["rg", "grep"])
@pytest.mark.parametrize("execution_tool", [None, "bash", "shell"])
def test_search_escape_follows_actual_execution_surface(monkeypatch, search_tool, execution_tool):
    import austere.core.tools.implementations.filesystem.common as fs_common

    monkeypatch.setattr(fs_common, "_RG_PATH", "/usr/bin/rg" if search_tool == "rg" else None)
    names = {"read_file", search_tool}
    if execution_tool is not None:
        names.add(execution_tool)
    content = {s.name: s.content for s in first_party_tool_instruction_sources(names)}["filesystem_read"]
    normalized = " ".join(content.split())

    assert f"`{search_tool}`" in content
    assert "austere://" in content
    assert "[text truncated]" in content
    assert "truncated=true" not in content
    assert "skipped_too_large_files" not in content
    assert "delegation" not in normalized
    if execution_tool is None:
        assert "bash" not in content and "shell" not in content
        assert "both normal choices" not in normalized
    else:
        assert "both normal choices" in normalized
        assert "never pass `austere://...`" in normalized
        assert "never austere:// URIs" in normalized


def test_base_tool_use_treats_text_search_as_equal_shell_choice():
    normalized = " ".join(REACT_TOOL_USE_PROMPT.split())

    assert "read/search tools before command execution" not in normalized
    assert "Text search is the exception" in normalized
    assert "filesystem read/search guidance" in normalized


def test_react_profile_keeps_split_layer_order_available():
    assembler = PromptAssembler(react_profile())

    assert [layer.name for layer in assembler.ordered_layers()] == [
        "austere.identity",
        "react.identity",
        "react.principles",
        "react.communication",
        "react.delivery",
        "react.runtime_reminders",
        "react.tool_use",
        "react.engineering_workflow",
        "react.safety",
        "react.turn_ending",
    ]
    assert [
        (message.role, llm_text(message)) for message in assembler.render_profile_messages(merge_adjacent_roles=False)
    ] == [
        ("system", AUSTERE_IDENTITY_PROMPT),
        ("system", REACT_IDENTITY_PROMPT),
        ("system", REACT_PRINCIPLES_PROMPT),
        ("system", REACT_COMMUNICATION_PROMPT),
        ("system", REACT_DELIVERY_PROMPT),
        ("system", RUNTIME_REMINDER_CONTRACT_PROMPT),
        ("system", REACT_TOOL_USE_PROMPT),
        ("system", REACT_ENGINEERING_WORKFLOW_PROMPT),
        ("system", REACT_SAFETY_PROMPT),
        ("system", REACT_TURN_ENDING_PROMPT),
    ]


def test_explorer_profile_keeps_split_layer_order_available():
    assembler = PromptAssembler(explorer_profile())

    assert [layer.name for layer in assembler.ordered_layers()] == [
        "explorer.identity",
        "explorer.truth",
        "explorer.boundaries",
        "explorer.method",
        "explorer.runtime_reminders",
        "explorer.reporting",
        "explorer.safety",
    ]
    assert [
        (message.role, llm_text(message)) for message in assembler.render_profile_messages(merge_adjacent_roles=False)
    ] == [
        ("system", EXPLORER_IDENTITY_PROMPT),
        ("system", TRUTH_AND_CONTEXT_PROMPT),
        ("system", EXPLORER_BOUNDARIES_PROMPT),
        ("system", EXPLORER_METHOD_PROMPT),
        ("system", RUNTIME_REMINDER_CONTRACT_PROMPT),
        ("system", EXPLORER_REPORTING_PROMPT),
        ("system", EXPLORER_SAFETY_PROMPT),
    ]


def test_prompt_assembler_orders_extra_layers_with_profile_layers():
    extra = (
        PromptLayer(
            name="instructions.project",
            role="system",
            content="Project rules.",
            priority=55,
            source="AGENTS.md",
        ),
    )

    names = [layer.name for layer in PromptAssembler(react_profile()).ordered_layers(extra_layers=extra)]

    assert names == [
        "austere.identity",
        "react.identity",
        "react.principles",
        "react.communication",
        "react.delivery",
        "react.runtime_reminders",
        "react.tool_use",
        "react.engineering_workflow",
        "instructions.project",
        "react.safety",
        "react.turn_ending",
    ]


def test_prompt_inventory_reports_core_profiles_without_thresholds(tmp_path):
    git_names = {"git_status", "git_log", "git_diff", "git_show", "git_refs"}
    assert not (git_names & REACT_TOOL_NAMES)
    assert git_names <= EXPLORER_TOOL_NAMES
    (tmp_path / "AGENTS.md").write_text("Project rule: keep prompt inventory stable.", encoding="utf-8")

    counts = dict(build_inventory(workspace=tmp_path, tool_mode="host", execution_tools_enabled=True))
    counter = TiktokenCounter()
    runtime_only = resolve_instructions(
        runtime_instruction_sources(
            cwd=tmp_path,
            tool_mode="host",
            workspaces=[tmp_path],
            execution_tools_enabled=True,
        )
    )
    react_without_tool_instructions = counter.count(
        PromptAssembler(react_profile()).render_profile_messages(extra_layers=runtime_only.layers)
    )

    assert set(counts) == {"react", "plan_reminder", "explorer", "compact"}
    assert all(isinstance(tokens, int) and tokens > 0 for tokens in counts.values())
    assert counts["react"] > counts["compact"]
    # The explorer subagent surface is a per-spawn cold-start fixed cost, so
    # it must stay well below the react surface (soft relation, no frozen
    # thresholds).
    assert counts["explorer"] < counts["react"]
    assert counts["react"] > react_without_tool_instructions


def test_compact_task_requests_summary_tags_without_transcript_wrapper():
    assert "<summary></summary>" in COMPACT_TASK_MESSAGE
    assert "<transcript>" not in COMPACT_TASK_MESSAGE


def test_shell_execution_instruction_names_the_current_platform_tools():
    content = shell_execution_instruction().content

    if os.name == "nt":
        assert "Shell execution guidelines" in content
        assert "PowerShell" in content
        assert "cmd.exe" in content
        assert "shell_output" in content
        assert "shell_kill" in content
        assert "bash_output" not in content
        assert "bash_kill" not in content
    else:
        assert "Bash execution guidelines" in content
        assert "bash_output" in content
        assert "bash_kill" in content
        assert "shell_output" not in content.lower()
        assert "shell_kill" not in content.lower()

    # The instruction names one platform's tools, never a merged "bash/shell".
    assert "bash/shell" not in content
    assert "`wait`" in content
    # Sandbox workarounds appear only when the caller marks the run sandboxed.
    assert "Sandbox notes" not in content


@pytest.mark.skipif(os.name == "nt", reason="sandbox backends are POSIX-only")
def test_shell_execution_instruction_appends_sandbox_workarounds_when_sandboxed():
    content = shell_execution_instruction(sandboxed=True).content

    assert "Sandbox notes" in content
    assert "XDG_CONFIG_HOME=/tmp/..." in content
    assert "sandbox=false" in content
    # The workarounds extend, not replace, the base execution guidance.
    assert "Bash execution guidelines" in content
    assert "`prefix`" in content


@pytest.mark.skipif(os.name == "nt", reason="sandbox backends are POSIX-only")
def test_shell_sandbox_git_guidance_is_platform_accurate(monkeypatch):
    from austere.core.tools.implementations.shell import instruction as shell_instruction

    monkeypatch.setattr(shell_instruction.sys, "platform", "darwin")
    darwin = shell_instruction.shell_execution_instruction(sandboxed=True).content

    monkeypatch.setattr(shell_instruction.sys, "platform", "linux")
    linux = shell_instruction.shell_execution_instruction(sandboxed=True).content
    # Seatbelt and bwrap differ on new-repo creation, so each platform gets its own git note.
    assert "git init/clone" in darwin
    assert "git init/clone" in linux
    assert darwin != linux


def test_shell_execution_instruction_detects_powershell_pipeline_chain(monkeypatch):
    from austere.core.tools.implementations.shell import instruction as shell_instruction

    monkeypatch.setattr(shell_instruction.os, "name", "nt")

    monkeypatch.setattr(shell_instruction, "_powershell_supports_pipeline_chain", lambda: True)
    supported = shell_instruction.shell_execution_instruction().content
    assert "`&&`" in supported
    assert "Windows PowerShell 5.1" not in supported

    monkeypatch.setattr(shell_instruction, "_powershell_supports_pipeline_chain", lambda: False)
    unsupported = shell_instruction.shell_execution_instruction().content
    assert "Windows PowerShell 5.1" in unsupported
