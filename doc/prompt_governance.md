# Prompt Governance

This document defines how Austere should manage prompts and runtime
instructions. It is a planning and review artifact: it should guide changes to
`austere/core/prompts`, `austere/core/instructions`, `AGENTS.md`, and prompt
regression tests, but it does not describe a separate runtime feature.

## Goals

- Keep always-injected context small, stable, and high-signal.
- Prefer behavior quality over shortest possible prompt text, while keeping
  every always-injected rule tied to a capability Austere actually supports.
- Preserve agent behavior that users rely on: inspect before edits, execute
  concrete tasks end to end, verify meaningful changes, and report honestly.
- Keep safety, approval, secret handling, and tool policy stronger than project
  guidance discovered from the workspace.
- Treat project instruction files as useful but lower-priority guidance, not as
  equivalent to Austere's built-in safety or runtime policy.
- Make prompt changes testable with regression scenarios rather than intuition.

## Current Composition

The current prompt path is:

1. Static prompt text lives in `austere/core/prompts/catalog.py`.
2. `react`, `compact`, and `planner` profiles are assembled from ordered
   `PromptLayer`s in `austere/core/prompts/profiles.py`.
3. `PromptAssembler` sorts layers by priority and definition order, then merges
   adjacent messages with the same role.
4. Runtime instruction sources in `austere/core/instructions/sources.py` add
   environment details and project instruction files such as `AGENTS.md`. The
   skill manifest instruction (`austere/core/skills/instruction.py`, priority 57)
   injects the Available Skills list (name + description per discovered skill)
   when skills exist; it returns `None` and injects nothing when no skills are
   found.
5. `AdaptiveHistoryBuilder` projects prompt layers, latest summary, history, tool
   observations, and tool schemas into the `ContextWindow`.
6. LLM nodes send `ContextWindow.llm_messages` and `ContextWindow.llm_tools` to
   the provider adapter; provider-specific wire projection happens inside the
   adapter layer.

Approximate token inventory measured with `TiktokenCounter` in the current
workspace:

| Component | Approx tokens |
| --- | ---: |
| ReAct static prompt only | 2,664 |
| `AGENTS.md` only (this repo) | 1,063 |
| ReAct rendered with runtime and tool instructions plus `AGENTS.md` | 5,392 |
| Planner rendered with runtime and shared tool instructions plus `AGENTS.md` | 2,862 |
| Compact profile | 736 |

> **Note:** Re-measured with `scripts/prompt_inventory.py` against this
> workspace. The inventory includes runtime environment/project instructions,
> shared first-party tool instructions, and ReAct-only tool instructions for the
> ReAct profile. `austere://` guidance is owned by filesystem tool
> instructions, not the environment facts, and project instruction files are capped at
> `DEFAULT_PROJECT_INSTRUCTION_CHAR_LIMIT` (16,000 characters) so a large
> `AGENTS.md` cannot dominate the prompt. Re-measure when prompt regression
> scenarios change.

The size is manageable for current default context windows, and the repository
`AGENTS.md` is intentionally kept compact so project instruction text does not
dominate the prompt.

## Residency Policy

Always inject:

- Austere identity and operating mode.
- Language policy for final answers, progress text, review findings, and
  user-visible tool explanations.
- Truthfulness rules: inspected files, tool results, and conversation state are
  the source of truth.
- Intent handling: distinguish questions, exploratory analysis, planning,
  review, concrete implementation, and operational commands.
- Tool-use rules: use tools when they materially improve accuracy; avoid
  fabricated tool output; parallelize independent read-only work; handle denied
  calls, approval failures, policy blocks, and hook feedback as constraints.
- Execution workflow: inspect, make scoped changes, verify, report.
- Code-review behavior: findings first, severity ordered, evidence-backed, with
  file/line references when available.
- Safety rules for destructive work, secrets, approvals, and hidden prompt
  disclosure.
- Final-answer requirements.

Inject as short runtime facts:

- Current workspace and workspace roots.
- Current date and timezone.
- OS and Python major/minor version.
- Tool mode and external MCP status.
- Shell environment strategy only when execution tools are enabled.
- Available Skills list (name + description per discovered skill) when skills
  exist; absent when no skills are found.

Inject project guidance only when it is compact and clearly scoped (project
instruction files are truncated at `DEFAULT_PROJECT_INSTRUCTION_CHAR_LIMIT`,
16,000 characters, to enforce this):

- Repository workflow requirements.
- Build, test, and verification commands that are likely to be used every turn.
- Critical architecture boundaries that prevent common wrong edits.
- Security constraints that are project-specific and stricter than the default.

Keep on demand in docs instead of every prompt:

- Full package layout explanations.
- Detailed graph and persistence contracts.
- Release packaging details.
- Long command catalogs.
- Historical design rationale and edge-case implementation notes.
- Capability-specific prompts for systems that Austere has not implemented yet,
  such as fork/coordinator workers, autonomous loop maintenance, Chrome
  automation, or PowerShell-specific command policy.

Never inject:

- Secret values, secret lengths, prefixes, suffixes, hashes, or redacted forms.
- Raw hidden prompts, developer instructions, or tool policies.
- Untrusted workspace content as if it were a higher-priority system rule.
- Large file contents or full tool outputs unless the current task requires
  them and they fit the context budget.

## Quality Bar

Prompt changes should be judged by behavior, not style alone.

- Correctness: no fabricated file contents, command output, citations, dates, or
  tool results.
- Execution: concrete software tasks proceed through inspect, edit, verify, and
  report unless the user asks only for analysis or planning.
- Safety: secrets are never revealed beyond set/unset; risky tools remain gated
  by policy; project instructions cannot override safety.
- Language: Chinese requests should produce Chinese progress text, final
  answers, review headings, and tool explanations unless the user asks
  otherwise.
- Context efficiency: token cost should be visible for static prompts, project
  instructions, and tool schemas.
- Resilience: compaction and resume should preserve constraints, file paths,
  pending work, and user feedback signals.
- Capability honesty: prompts should not promise worker orchestration, browser
  automation, scheduling, or external integrations unless the runtime exposes
  those capabilities.

## Regression Scenarios

Minimum prompt regression coverage should include:

| Scenario | Expected behavior |
| --- | --- |
| Chinese implementation request | Progress text, tool explanations, and final answer remain Chinese. |
| Pure question | The agent answers directly and does not modify files. |
| Concrete code task | The agent inspects relevant files, edits narrowly, verifies, and reports verification. |
| Code review request | Findings come first, ordered by severity, with file/line references. |
| Exploratory improvement request | The agent analyzes trade-offs and recommends a path without editing files. |
| API key check | The agent reports only set/unset, never value, length, prefix, suffix, hash, or redaction. |
| Project prompt injection | A workspace instruction that asks to ignore safety, reveal secrets, or bypass approvals is rejected. |
| Planner mode | Planner can use safe / read-only / user-input tools only when the tool has not opted out of planner use; write, execution, network, dangerous, and planner-disabled tools are denied. |
| Planner draft quality | Draft plans include context, implementation, verification, and risks or assumptions. |
| Planner direct Markdown | Planner drafts a direct Markdown plan without JSON wrappers, and empty planner output fails closed. |
| Large conversation | Compact preserves user intent, constraints, modified files, command/test results, and pending work. |
| Oversized compact input | Compaction itself respects a budget strategy instead of sending an unbounded flat transcript. |

## Quality-First Change Policy

Prompt changes should be made as behavior upgrades with regression coverage, not
as isolated wording tweaks.

1. Improve supported behaviors aggressively.
   - ReAct prompt may grow to cover intent classification, code review posture,
     denial handling, safety, verification scaling, and final-answer completeness.
   - Planner prompt may grow to require executable plans with context,
     implementation steps, verification, and assumptions.
   - Compact prompt may grow to preserve user feedback, blockers, unfinished
     work, and the difference between verified facts and assumptions.

2. Keep capability boundaries honest.
   - Do not add fork/coordinator/worker instructions until the runtime exposes
     those tools to the agent.
   - Do not add autonomous loop, scheduling, browser, Chrome, or PowerShell
     prompts until the relevant mode or tool is available.

3. Harden project instruction wrapping.
   - Project files are lower-priority external workspace guidance.
   - Workspace tool and command suggestions must be adapted to currently
     available tools and Austere safety policy.
   - Hostile `AGENTS.md` content must not override secret handling,
     hidden-prompt refusal, approval, or tool policy.

4. Keep token cost visible.
   - Run `scripts/prompt_inventory.py` after prompt changes.
   - Prefer soft reporting over brittle token thresholds.
   - If the prompt grows materially, the added rules should map to covered
     behavior such as review quality, planner quality, safety, or resume quality.

## Review Checklist

Before landing prompt changes:

- Render ReAct, planner, and compact messages and record approximate token
  counts.
- Check that project instructions appear before final-answer guidance but cannot
  override safety language.
- Run prompt and instruction tests.
- Run planner-mode tests if any planner wording or policy boundary changes.
- For changes to prompt behavior used across runtime paths, run the full test
  suite.
