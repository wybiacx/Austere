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
    REACT_DELIVERY_PROMPT,
    REACT_ENGINEERING_WORKFLOW_PROMPT,
    REACT_IDENTITY_PROMPT,
    REACT_PRINCIPLES_PROMPT,
    REACT_SAFETY_PROMPT,
    REACT_TOOL_USE_PROMPT,
    REACT_TURN_ENDING_PROMPT,
    ROLE_PROMPT,
    RUNTIME_REMINDER_CONTRACT_PROMPT,
)
from austere.core.prompts.model import PromptLayer, PromptProfile
from austere.core.prompts.profiles import compact_profile, planner_profile, react_profile
from austere.core.tools.implementations.filesystem import (
    filesystem_read_instruction,
    filesystem_write_instruction,
)
from austere.core.tools.implementations.git import git_tools_instruction
from austere.core.tools.implementations.plan_mode import exit_plan_mode_instruction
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

    assert "language of the user's latest natural-language request" in rendered
    assert "Do not switch to English" in rendered
    assert "code terms" in rendered
    assert "all user-visible text" in rendered
    assert "final answers" in rendered
    assert "progress updates" in rendered
    assert "tool-call explanation fields" in rendered
    assert "For Chinese requests" in rendered
    assert "report templates" in rendered
    assert "supplies an English" in rendered
    assert "executable commands" in rendered
    assert "Avoid emoji in user-visible prose" in rendered
    assert "quoted/source text" in rendered


def test_react_profile_includes_concrete_communication_guidance():
    messages = PromptAssembler(react_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    assert "shortest complete answer" in rendered
    assert "lead with the conclusion" in rendered
    assert "changes what the user decides" in rendered
    assert "structured report only when the user asks" in rendered
    assert "Prefer plain language and simple formatting" in rendered
    assert "technical terms only when" in rendered
    assert "they improve precision" in rendered
    assert "headings, lists, or tables only when they" in rendered
    assert "materially improve readability" in rendered
    assert "complete, readable sentences" in rendered
    assert "colon into a tool call" in rendered
    assert "Before the first tool call" in rendered
    assert "keep private reasoning" in rendered


def test_react_profile_includes_governing_principles():
    messages = PromptAssembler(react_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    assert "Principles:" in rendered
    assert "only source of truth" in rendered
    assert "Never fabricate tool results" in rendered
    assert "trust the tool output and revise the plan" in rendered
    assert "Means serve the goal" in rendered
    assert "instruments, not\n  the deliverable" in rendered
    assert "the user's stated goal" in rendered
    assert "scale effort to what is at stake" in rendered
    assert "finishing a procedure is\n  not finishing the task" in rendered
    # The safety carve-out keeps "means serve the goal" from reading as "the
    # goal justifies the means"; it must survive any later dedup pass.
    assert "approvals, and policy gates are not\n  means" in rendered
    assert "Craft decides efficiency and precision" in rendered
    assert "know the tools and the code before" in rendered
    assert "capability that already exists" in rendered
    assert "one well-aimed action over repeated trial and error" in rendered
    assert "Smallest verified change" in rendered
    assert "narrowest\n  change that fulfills the request" in rendered
    assert "most relevant\n  available check" in rendered
    assert "user's explicit request outranks defaults" in rendered
    assert "safety red lines, which never yield" in rendered
    assert "approval, policy check, or hook is a hard" in rendered
    assert "replan or change approach instead of repeating the call" in rendered


def test_react_profile_includes_intent_and_delivery_boundaries():
    messages = PromptAssembler(react_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    assert "Intent and delivery:" in rendered
    assert "Classify the request before acting" in rendered
    assert "direct question" in rendered
    assert "exploratory analysis" in rendered
    assert "let\n  the classification pick the deliverable" in rendered
    assert "Answer direct questions without modifying files" in rendered
    assert "trade-offs" in rendered
    assert "ranked diagnosis" in rendered
    assert "broad survey" in rendered
    assert "explicitly asks for implementation" in rendered
    assert "For review, audit, or inspection requests" in rendered
    assert "Resolve discoverable facts with read-only inspection" in rendered


def test_react_profile_prefers_read_only_investigation_before_clarifying():
    messages = PromptAssembler(react_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    # The "investigate first, ask only for decisions the user must make" rule is
    # stated once authoritatively in the delivery layer.
    assert "Resolve discoverable facts with read-only inspection before asking the user" in rendered
    assert "decisions the user must make" in rendered
    assert "risk tolerance" in rendered
    assert "safe and reversible" in rendered


def test_react_profile_tool_use_keeps_generic_tool_policy():
    messages = PromptAssembler(react_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    assert "Prefer the narrowest, lowest-risk tool" in rendered
    assert "dedicated first-party tools" in rendered
    assert "relative or mutable facts" in rendered
    assert "answer simple questions directly" in rendered
    assert "read-only calls in parallel" in rendered
    assert "diagnostic information" in rendered
    assert "Never use command execution to bypass" in rendered
    assert "bypass tool policy" in rendered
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
    assert "never pass `austere://...`" in content
    assert "shell redirection" in content
    assert "Only use URI namespaces" in content
    assert f"prefer the `{search_tool}` tool over slower broad shell commands" in content
    assert "narrow long-output commands" in content
    assert source.name == "filesystem_read"
    assert source.priority == 58


def test_filesystem_write_instruction_includes_expected_guidance():
    source = filesystem_write_instruction()
    content = source.content

    assert "Filesystem write guidance" in content
    assert "write_file" in content
    assert "update_file" in content
    assert "echo >" in content
    assert "heredocs" in content
    assert "`austere://memory/...`, use Markdown `.md` files" in content
    assert "not JSON, YAML, or other" in content
    assert "verify parent directories" in content
    assert "preview/diff output" in content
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
    assert "mutating actions such as staging" in content
    assert "shell/approval path" in content
    assert "not interfaces" in content
    assert source.name == "git_tools"
    assert source.priority == 59


def test_react_profile_includes_minimal_intervention_engineering_rules():
    messages = PromptAssembler(react_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    assert "entry points" in rendered
    assert "data" in rendered
    assert "flow" in rendered
    # Reuse of existing helpers/patterns is a principle; only the surrounding-code
    # conformance half is not derivable from it, so only that half lives here.
    assert "Match the naming and style of the surrounding code" in rendered
    assert "Follow existing project patterns" not in rendered
    assert "Keep every change scoped" in rendered
    assert "additions beyond what was asked" in rendered
    assert "unexpected or unrelated changes" in rendered
    assert "Prefer editing existing files" in rendered
    assert "Do not create README" in rendered
    assert "bugs directly instead of cleaning up nearby code" in rendered
    assert "hypothetical future" in rendered
    assert "reduce real complexity" in rendered
    assert "Add comments only for a non-obvious why" in rendered
    assert "actual UI" in rendered
    assert "blast radius" in rendered
    assert "reproduce the failure first" in rendered
    assert "Fix root causes, not symptoms" in rendered
    assert "If the same fix fails twice" in rendered
    assert "Before removing or renaming a function" in rendered
    assert "Never weaken verification" in rendered
    assert "temporary artifacts" in rendered


def test_react_profile_includes_execution_discipline():
    messages = PromptAssembler(react_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    assert "end to end" in rendered
    assert "safe and reversible" in rendered
    assert "approved plan is wrong or incomplete" in rendered
    assert "instead of silently diverging" in rendered


def test_react_profile_includes_turn_ending_contract():
    messages = PromptAssembler(react_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    assert "Ending your turn:" in rendered
    assert "Do not end your turn with a plan or promise" in rendered
    assert "state the exact blocker" in rendered
    assert "Offering optional follow-ups after the task is complete is fine" in rendered
    assert "Make the final answer self-sufficient" in rendered
    assert "verification status" in rendered
    assert "incidental investigation detail" in rendered
    assert "do not replace it" in rendered
    assert "name the files that changed" in rendered
    assert "relay the important lines" in rendered


def test_react_profile_includes_review_delivery_contract():
    messages = PromptAssembler(react_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    assert "deliver findings ordered by\n  severity" in rendered
    assert "behavioral risk" in rendered
    assert "cites the\n  tightest file" in rendered
    assert "missing tests" in rendered
    assert "speculative concerns" in rendered
    assert "no actionable issues" in rendered
    assert "Fix findings only when the user explicitly asks" in rendered


def test_react_profile_includes_git_safety_rules():
    messages = PromptAssembler(react_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    assert "For git staging," in rendered
    assert "specify exact files" in rendered
    assert "`git add .`" in rendered
    assert "`git add -A`" in rendered
    assert "Do not rewrite git history" in rendered
    assert "bypass or disable hooks" in rendered
    assert "force-push" in rendered
    assert "commit hook fails" in rendered


def test_react_profile_classifies_high_risk_actions():
    messages = PromptAssembler(react_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    assert "destructive, hard-to-reverse, or shared-state operations" in rendered
    assert "External-visible or shared-state actions" in rendered
    assert "authorization from the user's current request" in rendered
    assert "git push" in rendered
    assert "prior approval for one risky action is not permanent approval" in rendered
    assert "Do not use destructive actions as shortcuts" in rendered
    assert "non-destructive one or confirm first" in rendered
    assert "Before deleting, overwriting, or replacing" in rendered
    assert "unknown generated files" in rendered


def test_react_profile_keeps_split_layer_order_available():
    assembler = PromptAssembler(react_profile())

    assert [layer.name for layer in assembler.ordered_layers()] == [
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
    assert "<summary></summary>" in rendered
    assert "DATA, not a conversation with you" in rendered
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

    assert "language of the user's latest natural-language request" in rendered
    assert "Do not switch to English" in rendered
    assert "code terms" in rendered
    assert "all user-visible planner text" in rendered
    assert "plan text" in rendered
    assert "clarification" in rendered
    assert "review revisions" in rendered
    assert "headings" in rendered
    assert "tool-call explanation fields" in rendered
    assert "For Chinese requests" in rendered
    assert "report templates" in rendered
    assert "executable commands" in rendered
    assert "Avoid emoji in user-visible prose" in rendered
    assert "quoted/source text" in rendered


def test_planner_profile_requires_executable_markdown_plan_structure():
    messages = PromptAssembler(planner_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    assert "unstated design decisions" in rendered
    assert "executable Markdown plan" in rendered
    # The plan travels through this session's named plan file, not an
    # exit_plan_mode argument; the detailed file/review workflow lives in the
    # plan-mode instruction layer, the prompt keeps only the pointer.
    assert "austere://plans/" in rendered
    assert "`write_plan`" in rendered
    assert "`update_plan`" in rendered
    assert "calling `exit_plan_mode`" in rendered
    assert "plan-mode tool guidance" in rendered
    assert "`plan` argument" not in rendered
    # The generic denied-call rule must not swallow the exit denial loop.
    assert "reviewer feedback" in rendered
    assert "revise the\n  plan file and submit again" in rendered
    assert "Context, Implementation, Verification, and" in rendered
    assert "Risks / Assumptions" in rendered
    # Section names must not force English headings on non-English requests.
    assert "equivalents in the conversation language" in rendered
    assert "recommended approach" in rendered
    assert "alternative only when" in rendered
    assert "key files, modules, or subsystems" in rendered
    assert "project patterns" in rendered
    assert "end-to-end verification" in rendered
    assert "submitting a filler plan" in rendered
    assert '"decision":"draft"' not in rendered
    assert '"questions":[]' not in rendered
    assert "Planner output was not a valid structured decision" not in rendered


def test_planner_profile_defines_three_phase_workflow():
    messages = PromptAssembler(planner_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    # The three phases must appear as sections, in workflow order.
    explore = rendered.index("Phase 1 — Explore:")
    align = rendered.index("Phase 2 — Align:")
    finalize = rendered.index("Phase 3 — Finalize:")
    assert explore < align < finalize
    # Phases guide the work, not the reply format, and may loop back.
    assert "do not announce them mechanically" in rendered
    assert "return to an" in rendered
    assert "earlier phase" in rendered
    # Exploration answers discoverable facts before the user is asked.
    assert "Never ask the user for anything exploration can answer" in rendered
    # Alignment is conditional: assumptions beat blocking, so a headless run
    # (ask_user_question filtered out) still produces a draft plan.
    assert "This phase is conditional" in rendered
    assert "instead of blocking for clarification" in rendered
    assert "decisions only the user can make" in rendered


def test_planner_profile_includes_truth_secrets_and_tool_discipline():
    messages = PromptAssembler(planner_profile()).render_profile_messages()
    rendered = llm_text(messages[0])

    # Shared with the react profile so plan mode keeps the same red lines
    # while it inspects files and drafts a persisted plan document.
    assert "Truth and context:" in rendered
    assert "Never fabricate tool results" in rendered
    assert "tool output contradicts prior assumptions" in rendered
    assert "Never reveal secrets" in rendered
    assert "encoded forms, or partially redacted values" in rendered
    assert "read-only calls in parallel" in rendered
    assert "replan or change approach instead of repeating the call" in rendered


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
    assert "Use `cd` only when" in content
    assert "never prepend `cd <current-workspace>`" in content
    assert "Avoid newline-separated commands" in content
    assert "Always provide the required `prefix` argument" in content
    assert "shortest canonical" in content
    assert "not an approval bypass" in content
    assert "Remembered approval prefixes" in content
    assert "including pipelines, redirections" in content
    assert "only skip manual approval" in content
    assert "hard guards still" in content
    assert "Quote paths that contain spaces" in content
    assert "Avoid sleep-based waiting" in content
    assert "`run_in_background` argument" in content
    assert "execution tools bash/shell, run_in_background" not in content
    assert "`run_in_background` instead of appending `&`" in content
    # Sandbox workarounds appear only when the caller marks the run sandboxed.
    assert "Sandbox notes" not in content
    assert "HOME points at the real home" not in content
    assert source.name == "shell_execution"
    assert source.priority == 61


@pytest.mark.skipif(os.name == "nt", reason="sandbox backends are POSIX-only")
def test_shell_execution_instruction_appends_sandbox_workarounds_when_sandboxed():
    content = shell_execution_instruction(sandboxed=True).content

    # Imperative "when X fails do Y" advice lives here, not in the
    # declarative environment instruction.
    assert "Sandbox notes" in content
    assert "HOME points at the real home" in content
    assert "XDG_CONFIG_HOME=/tmp/..." in content
    assert "Scaffolding tools (create-next-app and similar)" in content
    assert "subdirectory of the workspace instead" in content
    assert "Git metadata (.git) is read-only in the sandbox" in content
    assert "sandbox=false escape, which requires " in content
    # The workarounds extend, not replace, the base execution guidance.
    assert "Bash execution guidelines" in content
    assert "Always provide the required `prefix` argument" in content


@pytest.mark.skipif(os.name == "nt", reason="sandbox backends are POSIX-only")
def test_shell_sandbox_git_guidance_is_platform_accurate(monkeypatch):
    from austere.core.tools.implementations.shell import instruction as shell_instruction

    monkeypatch.setattr(shell_instruction.sys, "platform", "darwin")
    darwin = shell_instruction.shell_execution_instruction(sandboxed=True).content
    assert "creating a new repo in the workspace (git init/clone) also fails" in darwin

    monkeypatch.setattr(shell_instruction.sys, "platform", "linux")
    linux = shell_instruction.shell_execution_instruction(sandboxed=True).content
    assert "creating a new repo (git init/clone) works in-sandbox" in linux
    assert "also fails" not in linux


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
    assert "current date" in content
    assert "timezone from the environment" in content
    assert source.name == "web_tools"
    assert source.priority == 62


def test_exit_plan_mode_instruction_includes_workflow_contract():
    source = exit_plan_mode_instruction()
    content = source.content

    # The instruction layer is the single home of the plan-file/review
    # workflow; the planner system prompt keeps only a pointer to it.
    assert "You are in plan mode" in content
    assert "write_plan" in content
    assert "update_plan" in content
    assert "austere://plans/" in content
    assert "rewrites" in content
    assert "submits only the file this session has written" in content
    assert "re-read it with read_file before calling update_plan" in content
    assert "old_string must match the file exactly" in content
    assert "no arguments" in content
    assert "Call it alone" in content
    assert "reviewer feedback" in content
    assert "still in plan mode" in content
    assert "begin executing" in content
    assert source.name == "exit_plan_mode"
    assert source.priority == 61


def test_ask_user_question_instruction_includes_expected_guidance():
    source = ask_user_question_instruction()
    content = source.content

    assert "ask_user_question usage" in content
    assert "cannot be inferred from" in content
    assert "Do not ask the user to confirm facts" in content
    assert "at most 4 questions" in content
    assert "at least 2 concrete options" in content
    assert "custom-response option" in content
    assert "do not include a custom" in content
    assert "plan mode" in content
    assert "execution mode" in content
    assert source.name == "ask_user_question"
    assert source.priority == 63
