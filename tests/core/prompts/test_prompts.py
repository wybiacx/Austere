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
from scripts.prompt_inventory import build_inventory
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
    # The degradation bullet names only the listed degradable tool.
    assert "Large git_diff output degrades" in git_content

    # Per-tool behavior bullets follow their tool: the search-preference and
    # default-exclude bullets return once rg/find_files are listed.
    full = {s.name: s.content for s in first_party_tool_instruction_sources({"read_file", "find_files", "rg", "bash"})}
    assert "prefer the `rg` tool" in full["filesystem_read"]
    assert "find_files skips common noisy directories" in full["filesystem_read"]
    assert "find_files skips" not in read_content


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
    assert "use git_show on one commit" in log_and_show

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
    # Turn-ending carve-out: a pending result the conclusion depends on is a
    # legitimate blocker (capability-neutral wording, governance-safe).
    assert "is a real blocker when your" in ROLE_PROMPT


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
    assert f"prefer the `{search_tool}` tool" in content
    assert f"prefer the `{other}` tool" not in content


def test_filesystem_read_guidance_scopes_searches_per_listed_tool(monkeypatch):
    # The scoping bullet renders per listed tool (capability honesty): each
    # parameter is claimed only alongside the tool that actually has it.
    import austere.core.tools.implementations.filesystem.common as fs_common

    monkeypatch.setattr(fs_common, "_RG_PATH", "/usr/bin/rg")

    def read_content(names):
        # Whitespace-normalized: the assertions target wording, and
        # wrap_bullet may split any phrase across a line break.
        content = {s.name: s.content for s in first_party_tool_instruction_sources(names)}["filesystem_read"]
        return " ".join(content.split())

    full = read_content({"read_file", "find_files", "rg", "bash"})
    # The stem sentence anchors the params: without it the parenthesized
    # lists could pass while attached to some unrelated bullet.
    assert "Scope searches before running them" in full
    assert "find_files (include, max_results)" in full
    assert "rg (glob, max_matches)" in full
    # The old half-sentence moved into the shell guidance's shaping ladder.
    assert "narrow long-output commands" not in full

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
    # Escape hatch (mirrors the git-family fallback bullet): the shell
    # fallback renders only alongside an execution tool, its gap examples
    # follow the listed tools, and the enumeration commands name whichever
    # search binary is actually registered.
    import austere.core.tools.implementations.filesystem.common as fs_common

    def read_content(names):
        content = {s.name: s.content for s in first_party_tool_instruction_sources(names)}["filesystem_read"]
        return " ".join(content.split())

    monkeypatch.setattr(fs_common, "_RG_PATH", "/usr/bin/rg")
    full = read_content({"read_file", "find_files", "rg", "bash"})
    assert "only when the dedicated tools do not cover the needed operation" in full
    assert "`rg -l` / `rg -c`" in full
    assert "patterns spanning multiple lines" in full
    assert "file discovery by modification time or size" in full
    assert "binary or non-UTF-8 content read_file cannot decode" in full
    # Incomplete-coverage semantics; rg has no size-skip fields to name.
    assert "truncated=true means incomplete coverage" in full
    assert "skipped_too_large_files" not in full
    assert "inspect specific files with read_file (offset/limit)" in full
    assert "fall back to a bash/shell search" in full

    # Gap examples follow the listed tools: without read_file/find_files
    # their clauses disappear.
    search_and_bash = read_content({"rg", "bash"})
    assert "only when the dedicated tools do not cover the needed operation" in search_and_bash
    assert "read_file" not in search_and_bash
    assert "modification time" not in search_and_bash

    # Without an execution tool the fallback bullet disappears entirely and
    # the coverage bullet keeps only the read_file tail.
    no_exec = read_content({"read_file", "rg"})
    assert "truncated=true means incomplete coverage" in no_exec
    assert "read_file (offset/limit)" in no_exec
    assert "bash" not in no_exec.lower()
    assert "shell" not in no_exec.lower()

    # The fallback bullet follows `present` like every other bullet: a
    # surface whose listed names all fall outside the registered family
    # (synthetic, e.g. "grep" while rg is registered) must not be told about
    # "the dedicated tools" it does not have.
    assert "dedicated tools" not in read_content({"grep", "bash"})

    # The pure-Python grep names its skip listing and its own enumeration
    # commands, never rg.
    monkeypatch.setattr(fs_common, "_RG_PATH", None)
    grep_variant = read_content({"read_file", "grep", "bash"})
    assert "truncated=true, or any file listed in skipped_too_large_files, means" in grep_variant
    assert "`grep -rl` / `grep -c`" in grep_variant
    assert not re.search(r"\brg\b", grep_variant)


def test_tool_use_prompt_keeps_dedicated_tool_escape_hatch():
    # The preference for dedicated tools is a default, not a prohibition:
    # without this clause, tool capability gaps leave the model no sanctioned
    # path to command execution.
    normalized = " ".join(REACT_TOOL_USE_PROMPT.split())
    assert "Fall back to command execution when no dedicated tool can express the operation." in normalized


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


def test_delivery_prompt_keeps_review_pushback_invariant():
    # Challenged findings are re-verified against evidence; the severity and
    # the observation retract independently, and tone never retracts either.
    # The tokens are the contract, the surrounding wording is not; normalize
    # whitespace so line wrapping cannot break a token.
    normalized = " ".join(REACT_DELIVERY_PROMPT.split())
    assert "re-verify against the evidence" in normalized
    assert "withdraw the severity and the observation separately" in normalized
    assert "never because of tone" in normalized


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


def test_explorer_profile_limits_misdelegated_tasks_to_separable_facts():
    identity = " ".join(EXPLORER_IDENTITY_PROMPT.split())
    boundaries = " ".join(EXPLORER_BOUNDARIES_PROMPT.split())
    assert "read-only fact finder" in identity
    assert "not evaluate or decide" in identity
    assert "Report facts and evidence only" in boundaries
    assert "Do not provide reviews, correctness verdicts" in boundaries
    for excluded in (
        "bug classification",
        "severity/risk ranking",
        "root-cause diagnosis",
        "prioritization",
        "design choices",
        "recommendations",
        "acceptance decisions",
    ):
        assert excluded in boundaries
    assert "If TASK or OUTPUT CONTRACT asks for evaluation or advice" in boundaries
    assert "complete only the separable fact-finding portion" in boundaries
    assert "state which requested judgments you did not perform" in boundaries
    assert "If none is separable, state the scope limitation" in boundaries
    assert "The output contract does not expand your role" in boundaries


def test_explorer_method_distinguishes_evidence_claims_and_search_gaps():
    method = " ".join(EXPLORER_METHOD_PROMPT.split())
    assert "Attach file:line evidence to each factual finding" in method
    assert "Static reading is not runtime verification" in method
    assert "a test's assertions are not proof that it ran or passed" in method
    assert "Attribute documentation and comment claims to their sources" in method
    assert "Keep observations separate from claims" in method
    assert "state the searched paths/patterns and any truncation or unread scope" in method
    assert 'Put unconfirmed facts in a final "Open questions"' in method
    assert "without speculative explanations, candidate root causes, or suggestions" in method


def test_explorer_reporting_follows_output_contract_without_mandatory_summary():
    reporting = " ".join(EXPLORER_REPORTING_PROMPT.split())
    assert "Do not add evaluations or recommendations" in reporting
    assert "Follow the OUTPUT CONTRACT directly, putting important findings first" in reporting
    assert "Do not add a separate summary or repeat findings unless the contract asks for it" in reporting
    assert "FIRST paragraph must be self-contained" not in reporting
    assert "completion notification preview" not in reporting
    assert "Lead with the conclusion" not in reporting
    assert "verifiable conclusions" not in reporting


def test_explorer_profile_reuses_shared_fragments_verbatim():
    # Safety red lines are single shared fragments (concept integrity): the
    # explorer safety body must be exactly the react safety layer's tail, and
    # main agents keep their resident truth and safety rules while planning.
    explorer_safety_body = EXPLORER_SAFETY_PROMPT.split("Safety:\n", 1)[1]
    assert explorer_safety_body in REACT_SAFETY_PROMPT
    # The language rule for the answer lives in the reporting layer.
    assert "main language of the TASK text" in EXPLORER_REPORTING_PROMPT


def test_context_economy_fragment_is_shared_verbatim_across_surfaces():
    # Both resident tool-using profiles share context economy. It must also
    # suit the explorer, whose tool surface has no shell.
    from austere.core.prompts import catalog

    fragment = catalog._CONTEXT_ECONOMY
    assert fragment in REACT_TOOL_USE_PROMPT
    assert fragment in EXPLORER_METHOD_PROMPT
    # Word-start matching bans the word and its derivatives (pipe, piped,
    # pipeline) without firing on words that merely contain it (detail,
    # curtail).
    lowered = fragment.lower()
    for shell_word in ("shell", "bash", "pipe", "tail"):
        assert not re.search(rf"\b{shell_word}", lowered)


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


def test_compact_task_is_self_contained_and_does_not_require_a_system_profile():
    assert "preceding conversation" in COMPACT_TASK_MESSAGE
    assert "Do not call tools" in COMPACT_TASK_MESSAGE
    assert "<summary></summary>" in COMPACT_TASK_MESSAGE
    assert "<transcript>" not in COMPACT_TASK_MESSAGE
    assert "following your system prompt" not in COMPACT_TASK_MESSAGE


def test_compact_task_leads_with_current_task_and_delivery_status_without_repetition():
    assert "1. Goals and boundaries: start with a brief statement of the current task and delivery status" in (
        COMPACT_TASK_MESSAGE
    )
    assert "without repeating status across sections" in COMPACT_TASK_MESSAGE
    assert "when no work remains; do not invent a next task" in COMPACT_TASK_MESSAGE


def test_compact_task_sizes_summary_for_continuation_and_preserves_unfinished_work():
    assert "Scale length to remaining work and the information needed for the next action or answer" in (
        COMPACT_TASK_MESSAGE
    )
    assert "For unfinished work, retain enough detail to reproduce problems, resume execution, or make decisions" in (
        COMPACT_TASK_MESSAGE
    )
    assert "Preserve uncommitted changes, pending edits, unresolved failures" in COMPACT_TASK_MESSAGE
    assert "verification or delivery still owed" in COMPACT_TASK_MESSAGE
    assert "Scale length to task complexity" not in COMPACT_TASK_MESSAGE


def test_compact_task_condenses_completed_and_delivered_work_including_tool_work():
    assert "For completed and delivered work of any kind, including code and tool work" in COMPACT_TASK_MESSAGE
    assert "verification scope and limitations, and useful retrieval references" in COMPACT_TASK_MESSAGE
    assert (
        "file lists, execution steps, and test breakdowns only when they could change a subsequent action or answer"
        in COMPACT_TASK_MESSAGE
    )
    assert "completed non-tool work" not in COMPACT_TASK_MESSAGE


def test_compact_task_keeps_inline_state_without_assuming_resource_backups():
    assert "Keep goals, authorization, key conclusions, and next actions inline" in COMPACT_TASK_MESSAGE
    assert "do not assume every historical" in COMPACT_TASK_MESSAGE
    assert "detail has a resource backup" in COMPACT_TASK_MESSAGE
    assert "Retain known unread, failed, or" in COMPACT_TASK_MESSAGE
    assert "unavailable states and enough inline context to continue" in COMPACT_TASK_MESSAGE


def test_shell_execution_instruction_names_the_current_platform_tools():
    content = shell_execution_instruction().content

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

    # The instruction names one platform's tools, never a merged "bash/shell".
    assert "bash/shell" not in content
    # Background completion is push-notified; the instruction forbids polling.
    assert "notified automatically" in content
    assert "in a loop just to wait for completion" in content
    # The one sanctioned way to wait: a single blocking `wait`, never a sleep.
    assert "once with `wait` (seconds)" in content
    assert "never use it as a sleep" in content
    # A command whose result is needed to continue runs in the foreground from
    # the start — background-then-wait is only for already-backgrounded tasks.
    assert "in the foreground with a sufficient timeout" in content
    assert "backgrounding it and waiting" in content
    # Sandbox workarounds appear only when the caller marks the run sandboxed.
    assert "Sandbox notes" not in content


def test_shell_guidance_shapes_output_and_diagnoses_progressively():
    from austere.core.tools.implementations.shell import instruction as shell_instruction

    content = shell_execution_instruction().content

    # Graded ladder: native flags first, then structure-matched filtering.
    assert "quiet/summary/filter flags first" in content
    assert "matches the output's structure" in content
    # Two-phase: stop at the summary on success, re-run narrowed on failure.
    assert "Verify with a summary first" in content
    assert "narrowed to the failing files, tests, or targets" in content
    # Expensive/non-repeatable exception: the cap is a backstop, not a plan.
    assert "expensive or non-repeatable commands" in content
    assert "a backstop, not the" in content
    # The old cap-reliant default is gone.
    assert "run the command directly first" not in content
    assert "inspect the capped" not in content
    if os.name == "nt":
        assert "Select-Object -Last" in content
        assert "Select-String to extract the relevant lines" in content
        assert "ConvertFrom-Json piped into property selection" in content
    else:
        assert "grep/awk/jq" in content
        assert "Never blind-tail" in content
    # Drift guard for the platform the suite is NOT running on: the shared
    # block is baked into the POSIX template and rendered into the Windows
    # one through its format placeholder, so neither copy can drift alone.
    assert shell_instruction._SUMMARY_FIRST_DIAGNOSIS in shell_instruction._SHELL_EXECUTION_GUIDANCE_POSIX
    assert "{summary_first_diagnosis}" in shell_instruction._SHELL_EXECUTION_GUIDANCE_WINDOWS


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
