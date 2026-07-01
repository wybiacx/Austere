from __future__ import annotations

import os

import pytest

from austere.app.config import ROLE_PROMPT as APP_ROLE_PROMPT
from austere.core.context.token_counter import TiktokenCounter
from austere.core.instructions import resolve_instructions, runtime_instruction_sources
from austere.core.prompts.assembler import PromptAssembler
from austere.core.prompts.catalog import (
    COMPACT_SYSTEM_PROMPT,
    COMPACT_TASK_MESSAGE,
    PLAN_SYSTEM_PROMPT,
    REACT_COMMUNICATION_PROMPT,
    REACT_ENGINEERING_WORKFLOW_PROMPT,
    REACT_EXECUTION_PROMPT,
    REACT_FINAL_ANSWER_PROMPT,
    REACT_IDENTITY_PROMPT,
    REACT_INTENT_HANDLING_PROMPT,
    REACT_REVIEW_PROMPT,
    REACT_SAFETY_PROMPT,
    REACT_TOOL_USE_PROMPT,
    REACT_TRUTH_AND_CONTEXT_PROMPT,
    ROLE_PROMPT,
)
from austere.core.prompts.model import PromptLayer, PromptProfile
from austere.core.prompts.profiles import compact_profile, planner_profile, react_profile
from austere.core.tools.implementations.filesystem import (
    filesystem_read_instruction,
    filesystem_write_instruction,
)
from austere.core.tools.implementations.git import git_tools_instruction
from austere.core.tools.implementations.shell import shell_execution_instruction
from austere.core.tools.implementations.user_question import ask_user_question_instruction
from austere.core.tools.implementations.web import web_tools_instruction
from scripts.prompt_inventory import build_inventory
from tests.llm_helpers import llm_text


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


def test_react_profile_refuses_hidden_prompt_disclosure():
    messages = PromptAssembler(react_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    assert "this conversation's" in rendered
    assert "active system prompts" in rendered
    assert "refuse briefly" in rendered
    assert "safety" in rendered
    assert "visible" in rendered
    assert "repository code" in rendered


def test_react_profile_language_rule_covers_user_visible_tool_text():
    messages = PromptAssembler(react_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    assert "Output language policy" in rendered
    assert "mixed-language requests" in rendered
    assert "natural-language instruction" in rendered
    assert "Do not switch to English" in rendered
    assert "technical words" in rendered
    assert "reports" in rendered
    assert "review findings" in rendered
    assert "tool-call" in rendered
    assert "English report templates" in rendered
    assert "provides an English template" in rendered
    assert "approval explanations" in rendered
    assert "executable commands" in rendered
    assert "Avoid emoji in user-visible prose" in rendered
    assert "quoted/source text" in rendered
    assert "materially" in rendered


def test_react_profile_includes_concrete_communication_guidance():
    messages = PromptAssembler(react_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    assert "shortest answer that fully addresses" in rendered
    assert "progress updates" in rendered
    assert "make the first sentence state" in rendered
    assert "returning to the thread" in rendered
    assert "Before the first tool call" in rendered
    assert "keep private reasoning out of user-visible text" in rendered
    assert "Default to the shortest answer" in rendered
    assert "only when it changes what the user decides" in rendered
    assert "Make the final answer self-sufficient" in rendered
    assert "without repeating incidental" in rendered
    assert "do not replace it" in rendered
    assert "Restate important command output" in rendered
    assert "test failures" in rendered
    assert "colon to introduce a tool call" in rendered


def test_react_profile_includes_intent_handling_boundaries():
    messages = PromptAssembler(react_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    assert "Intent handling:" in rendered
    assert "direct question" in rendered
    assert "exploratory" in rendered
    assert "analysis" in rendered
    assert "For direct questions, answer directly without modifying files" in rendered
    assert "trade-offs" in rendered
    assert "recommend a path" in rendered
    assert "ranked diagnosis" in rendered
    assert "broad survey" in rendered
    assert "implementing changes only when the user" in rendered
    assert "explicitly asks for implementation" in rendered
    assert "For review, audit, or inspection requests" in rendered
    assert "fix them only when" in rendered
    assert "Resolve discoverable facts with read-only inspection" in rendered


def test_react_profile_prefers_read_only_investigation_before_clarifying():
    messages = PromptAssembler(react_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    # The "investigate first, ask only for decisions the user must make" rule is
    # stated once authoritatively in the intent-handling layer.
    assert "Resolve discoverable facts with read-only inspection before asking the user" in rendered
    assert "decisions the user must make" in rendered
    assert "risk tolerance" in rendered
    assert "safe and reversible" in rendered


def test_react_profile_tool_use_keeps_generic_tool_policy():
    messages = PromptAssembler(react_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    assert "Use tools when they materially improve accuracy" in rendered
    assert "Prefer the narrowest, lowest-risk tool" in rendered
    assert "Prefer dedicated first-party tools over command execution" in rendered
    assert "relative or mutable facts" in rendered
    assert "Answer simple questions directly" in rendered
    assert "parallel read-only calls" in rendered
    assert "approval, policy, or hook failures" in rendered
    assert "trying to bypass the decision" in rendered
    assert "`austere://` values are Austere internal resource URIs" not in rendered
    assert "For read-only git inspection" not in rendered


@pytest.mark.parametrize(
    ("rg_path", "search_tool"),
    [("/usr/bin/rg", "rg"), (None, "grep")],
    ids=["rg", "grep"],
)
def test_filesystem_read_instruction_includes_expected_guidance(monkeypatch, rg_path, search_tool):
    import austere.core.tools.implementations.filesystem.common as fs_common

    monkeypatch.setattr(fs_common, "_RG_PATH", rg_path)
    source = filesystem_read_instruction()
    content = source.content

    assert "Filesystem read/search guidance" in content
    assert "read_file" in content
    assert "list_directory" in content
    assert "find_files" in content
    assert "file_info" in content
    assert "`austere://` values are Austere internal resource URIs, not shell paths" in content
    assert "Never pass `austere://...`" in content
    assert "shell redirection" in content
    assert "Only use URI namespaces" in content
    assert f"prefer the `{search_tool}` tool over slower broad shell commands" in content
    assert "Narrow long-output commands" in content
    assert source.name == "filesystem_read"
    assert source.priority == 58


def test_filesystem_write_instruction_includes_expected_guidance():
    source = filesystem_write_instruction()
    content = source.content

    assert "Filesystem write guidance" in content
    assert "write_file" in content
    assert "update_file" in content
    assert "preview_update_file" in content
    assert "echo >" in content
    assert "heredocs" in content
    assert "`austere://memory/...`, use Markdown `.md` files" in content
    assert "not JSON, YAML, or other" in content
    assert "verify parent directories" in content
    assert "preview/diff output" in content
    assert "trying to bypass the decision" in content
    assert source.name == "filesystem_write"
    assert source.priority == 64


def test_git_tools_instruction_includes_expected_guidance():
    source = git_tools_instruction()
    content = source.content

    assert "Git tool guidance" in content
    assert "For read-only git inspection" in content
    assert "git_status" in content
    assert "git_log" in content
    assert "git_diff" in content
    assert "git_show" in content
    assert "git_refs" in content
    assert "raw git commands" in content
    assert "dedicated git tools do not cover" in content
    assert "Mutating git actions" in content
    assert "shell/approval path" in content
    assert "staging, committing" in content
    assert source.name == "git_tools"
    assert source.priority == 59


def test_react_profile_includes_minimal_intervention_engineering_rules():
    messages = PromptAssembler(react_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    assert "entry points" in rendered
    assert "data" in rendered
    assert "flow" in rendered
    assert "Keep every change scoped" in rendered
    assert "additions beyond what was asked" in rendered
    assert "unexpected or unrelated changes" in rendered
    assert "Prefer editing existing files" in rendered
    assert "Do not create README" in rendered
    assert "fix the bug directly" in rendered
    assert "hypothetical future requirements" in rendered
    assert "premature abstraction" in rendered
    assert "Add code comments sparingly" in rendered
    assert "non-obvious why" in rendered
    assert "actual UI" in rendered
    assert "blast radius" in rendered


def test_react_profile_includes_review_mode_contract():
    messages = PromptAssembler(react_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    assert "Review mode:" in rendered
    assert "lead with findings ordered by severity" in rendered
    assert "behavioral risk" in rendered
    assert "file and line" in rendered
    assert "missing tests" in rendered
    assert "unsupported guesses" in rendered
    assert "no actionable issues" in rendered


def test_react_profile_includes_git_safety_rules():
    messages = PromptAssembler(react_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    assert "For git staging, specify exact files" in rendered
    assert "`git add .`" in rendered
    assert "`git add -A`" in rendered
    assert "Do not change git config" in rendered
    assert "`--no-verify`" in rendered
    assert "force-push" in rendered
    assert "reset hard" in rendered
    assert "commit hook fails" in rendered


def test_react_profile_classifies_high_risk_actions():
    messages = PromptAssembler(react_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    assert "destructive operations" in rendered
    assert "hard-to-reverse changes" in rendered
    assert "shared-state changes" in rendered
    assert "uploads to third-party services" in rendered
    assert "External-visible or shared-state actions require explicit authorization" in rendered
    assert "git push" in rendered
    assert "Slack/email" in rendered
    assert "prior approval for one risky action is not permanent approval" in rendered
    assert "Do not use destructive actions as shortcuts" in rendered
    assert "Before deleting, overwriting, or replacing" in rendered
    assert "lock files" in rendered


def test_react_profile_keeps_split_layer_order_available():
    assembler = PromptAssembler(react_profile())

    assert [layer.name for layer in assembler.ordered_layers()] == [
        "react.identity",
        "react.communication",
        "react.intent_handling",
        "react.truth_and_context",
        "react.tool_use",
        "react.execution",
        "react.engineering_workflow",
        "react.review",
        "react.safety",
        "react.final_answer",
    ]
    assert [
        (message.role, llm_text(message)) for message in assembler.render_profile_messages(merge_adjacent_roles=False)
    ] == [
        ("system", REACT_IDENTITY_PROMPT),
        ("system", REACT_COMMUNICATION_PROMPT),
        ("system", REACT_INTENT_HANDLING_PROMPT),
        ("system", REACT_TRUTH_AND_CONTEXT_PROMPT),
        ("system", REACT_TOOL_USE_PROMPT),
        ("system", REACT_EXECUTION_PROMPT),
        ("system", REACT_ENGINEERING_WORKFLOW_PROMPT),
        ("system", REACT_REVIEW_PROMPT),
        ("system", REACT_SAFETY_PROMPT),
        ("system", REACT_FINAL_ANSWER_PROMPT),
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
        "react.identity",
        "react.communication",
        "react.intent_handling",
        "react.truth_and_context",
        "react.tool_use",
        "react.execution",
        "react.engineering_workflow",
        "react.review",
        "instructions.project",
        "react.safety",
        "react.final_answer",
    ]


def test_prompt_inventory_reports_core_profiles_without_thresholds(tmp_path):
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
    planner_without_tool_instructions = counter.count(
        PromptAssembler(planner_profile()).render_profile_messages(extra_layers=runtime_only.layers)
    )

    assert set(counts) == {"react", "planner", "compact"}
    assert all(isinstance(tokens, int) and tokens > 0 for tokens in counts.values())
    assert counts["react"] > counts["compact"]
    assert counts["planner"] > counts["compact"]
    assert counts["react"] > react_without_tool_instructions
    assert counts["planner"] > planner_without_tool_instructions


def test_compact_profile_renders_system_then_task_message():
    messages = PromptAssembler(compact_profile()).render_profile_messages()

    assert [(message.role, llm_text(message)) for message in messages] == [
        ("system", COMPACT_SYSTEM_PROMPT),
        ("user", COMPACT_TASK_MESSAGE),
    ]
    rendered = "\n".join(llm_text(message) for message in messages)
    assert "plain Markdown" in rendered
    assert "Do NOT use XML" in rendered
    assert "dense but complete" in rendered
    assert "Preserve continuity over brevity" in rendered
    assert "Modified files" in rendered
    assert "User feedback signals" in rendered
    assert "Distinguish verified facts from assistant assumptions" in rendered
    assert "current unfinished task" in rendered
    assert "last known blocker" in rendered
    assert "non-functional requests as real completed tasks" in rendered
    assert "Reduce greetings, casual conversation" in rendered
    assert "Do not discard a turn only because it is non-functional" in rendered
    assert "asked the assistant not to do" in rendered
    assert "compress away any detail" in rendered
    assert "Never preserve secrets" in rendered
    assert "lengths, prefixes, suffixes" in rendered
    assert "present, missing, configured, or not configured" in rendered
    assert "<summary>" not in rendered


def test_planner_profile_does_not_include_react_system_prompt():
    messages = PromptAssembler(planner_profile()).render_profile_messages()
    rendered = "\n".join(str(llm_text(message) or "") for message in messages)

    assert [(message.role, llm_text(message)) for message in messages] == [("system", PLAN_SYSTEM_PROMPT)]
    assert ROLE_PROMPT not in rendered


def test_planner_profile_refuses_hidden_prompt_disclosure():
    messages = PromptAssembler(planner_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    assert "this conversation's" in rendered
    assert "active system prompts" in rendered
    assert "refuse briefly" in rendered
    assert "safety" in rendered
    assert "visible" in rendered
    assert "repository code" in rendered


def test_planner_profile_language_rule_covers_user_visible_planner_text():
    messages = PromptAssembler(planner_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    assert "Output language policy" in rendered
    assert "same language the user used" in rendered
    assert "mixed-language requests" in rendered
    assert "natural-language instruction" in rendered
    assert "Do not switch to English" in rendered
    assert "technical words" in rendered
    assert "plan text" in rendered
    assert "clarification questions" in rendered
    assert "headings" in rendered
    assert "tool-call" in rendered
    assert "English report templates" in rendered
    assert "provides an English template" in rendered
    assert "executable commands" in rendered
    assert "Avoid emoji in user-visible prose" in rendered
    assert "quoted/source text" in rendered
    assert "materially" in rendered


def test_planner_profile_requires_executable_markdown_plan_structure():
    messages = PromptAssembler(planner_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    assert "unstated design decisions" in rendered
    assert "direct\n  Markdown" in rendered
    assert "output only the Markdown plan" in rendered
    assert "Do not wrap it in\n  JSON" in rendered
    assert "executable Markdown" in rendered
    assert "Context, Implementation, Verification, and Risks /" in rendered
    assert "recommended approach" in rendered
    assert "alternatives only when" in rendered
    assert "key files, modules, or subsystems" in rendered
    assert "existing project patterns" in rendered
    assert "end-to-end verification" in rendered
    assert '"decision":"draft"' not in rendered
    assert '"questions":[]' not in rendered
    assert "Planner output was not a valid structured decision" not in rendered


def test_shell_execution_instruction_includes_expected_guidance():
    source = shell_execution_instruction()
    content = source.content

    if os.name == "nt":
        assert "Shell execution guidelines" in content
        assert "runs PowerShell by default" in content
        assert "falling back to cmd.exe" in content
        assert "shell_output" in content
        assert "shell_kill" in content
        assert "bash_output" not in content
        assert "bash_kill" not in content
        assert "shell_output and stop tasks with shell_kill" in content
    else:
        assert "Bash execution guidelines" in content
        assert "bash_output" in content
        assert "bash_kill" in content
        assert "shell_output" not in content.lower()
        assert "shell_kill" not in content.lower()
        assert "bash_output and stop tasks with bash_kill" in content

    assert "Bash/shell execution guidelines" not in content
    assert "bash/shell" not in content
    assert "Avoid `cd`" in content
    assert "Do not prepend `cd <current-workspace>`" in content
    assert "Use `cd` only when" in content
    assert "Avoid newline-separated commands" in content
    assert "Always provide the required `prefix` argument" in content
    assert "shortest canonical" in content
    assert "not an approval bypass" in content
    assert "Remembered approval prefixes" in content
    assert "only skip manual approval" in content
    assert "hard guards still run" in content
    assert "Quote paths that contain spaces" in content
    assert "Verify parent directories" in content
    assert "Avoid sleep-based waiting" in content
    assert "`run_in_background` argument" in content
    assert "execution tools bash/shell, run_in_background" not in content
    assert "`run_in_background` instead of appending `&`" in content
    assert source.name == "shell_execution"
    assert source.priority == 61


def test_shell_execution_instruction_detects_powershell_pipeline_chain(monkeypatch):
    from austere.core.tools.implementations.shell import instruction as shell_instruction

    monkeypatch.setattr(shell_instruction.os, "name", "nt")

    monkeypatch.setattr(shell_instruction, "_powershell_supports_pipeline_chain", lambda: True)
    supported = shell_instruction.shell_execution_instruction().content
    assert "The `&&`, `||`, and `|` operators work in PowerShell." in supported
    assert "use `&&` only for dependent steps" in supported
    assert "Windows PowerShell 5.1" not in supported

    monkeypatch.setattr(shell_instruction, "_powershell_supports_pipeline_chain", lambda: False)
    unsupported = shell_instruction.shell_execution_instruction().content
    assert "not supported in Windows PowerShell 5.1" in unsupported
    assert "do not use `&&`" in unsupported
    assert "The `&&`, `||`, and `|` operators work" not in unsupported


def test_web_tools_instruction_includes_expected_guidance():
    source = web_tools_instruction()
    content = source.content

    assert "web_search" in content
    assert "web_fetch" in content
    assert "Use web_search for discovery" in content
    assert "raw/API endpoint" in content
    assert "current date and timezone" in content
    assert source.name == "web_tools"
    assert source.priority == 62


def test_ask_user_question_instruction_includes_expected_guidance():
    source = ask_user_question_instruction()
    content = source.content

    assert "ask_user_question usage" in content
    assert "cannot be inferred from" in content
    assert "Do not ask the user to confirm facts" in content
    assert "at most 4 questions" in content
    assert "at least 2 concrete options" in content
    assert "always adds a final custom-response option" in content
    assert "do not include a custom" in content
    assert "Socratic questions" in content
    assert "plan mode" in content
    assert "execution mode" in content
    assert source.name == "ask_user_question"
    assert source.priority == 63
