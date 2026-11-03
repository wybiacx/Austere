"""Construction options of AgentRuntimeV2, validated at construction.

The field list is the runtime constructor's signature. Model settings that a
session can switch (llm_config, model_provider_alias, token_budget,
compact_threshold, max_auto_steps, retry_delays) are initial values here;
the live values are owned by ModelService. `instructions`, `run_store`,
`tool_journal` and `force_compact` are likewise only initial values.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from austere.core.instructions import InstructionBundle
from austere.core.persistence import RunStore
from austere.core.prompts import RESERVED_PROFILE_NAMES, PromptProfile, contract_layer_violations
from austere.core.tools.assembly import TASK_TOOL_NAMES
from austere.core.tools.contracts import RiskLevel, ToolProvider
from austere.core.tools.flow import ToolInvocationJournal
from austere.core.tools.flow.policy import PolicySet, build_default_tool_policy
from austere.core.tools.implementations.shell import execution_tool_name
from austere.core.tools.implementations.subagent import SubagentExecutor
from austere.core.tools.implementations.web import WebSearchConfig
from austere.core.tools.providers import MCPServerConfig, ToolSelection


@dataclass
class RuntimeOptions:
    llm_config: dict
    model_provider_alias: str = field(default="", kw_only=True)
    tool_mode: str = "host"
    mcp_mode: str | None = None
    mcp_workspace: list[str] | None = None
    max_auto_steps: int | None = None
    token_budget: int = 200000
    # Matches app.config.DEFAULT_COMPACT_THRESHOLD (the CLI always resolves and
    # passes an explicit value; this default covers direct embedding).
    compact_threshold: float = 0.9
    # LLM retry backoff schedule (the `retry_delays` runtime knob); the length
    # is the retry budget. None = the built-in schedule in austere.core.llm.retry.
    retry_delays: tuple[float, ...] | None = None
    force_compact: bool = False
    minimal_env: bool = False
    env_allow: list[str] = field(default_factory=list)
    # Extra sandbox-writable roots for the shell sandbox (sandbox tool-mode
    # only; validated fail-closed at execution-tool configure time).
    sandbox_writable: list[str] = field(default_factory=list)
    mcp_server_configs: list[MCPServerConfig] | None = None
    # File that collects stdio MCP servers' stderr. None inherits the process
    # stderr (fd 2), which writes straight onto the terminal — the CLI points
    # it at its log directory so server chatter never bypasses the TUI.
    mcp_stderr_log: str | Path | None = None
    # Optional subset of the assembled tool surface. When set, the LLM only sees
    # the surviving tools (see FilteredToolProvider). None = full tool set.
    tool_selection: ToolSelection | None = None
    # Tool providers the embedding application supplies (SDK tools= /
    # Host host_tools). Appended after the first-party and MCP providers,
    # so a duplicate name fails assembly, and filtered by tool_selection
    # like any other tool. Explorer runtimes reject them (see
    # _validate_explorer_surface).
    extra_tool_providers: Sequence[ToolProvider] = ()
    # Register the enter_plan_mode tool so the agent can enter plan mode on
    # its own. Gates only agent-initiated entry: exit_plan_mode is always
    # registered so an entered plan mode always has an exit. Headless assembly
    # disables entry by default — with no approval callback exit_plan_mode is
    # never approved under manual/auto_edits, so an unattended run
    # entering plan mode would stall instead of finishing its work. (An
    # explicit approval="auto" auto-approves before the callback, executing
    # the plan unreviewed — the configured full-auto semantics.)
    plan_mode_tool: bool = True
    # Resident prompt profile for the main surface. "react" is the
    # interactive engineering assistant; "explorer" is the read-only
    # exploration subagent (see prompts/profiles.explorer_profile). A
    # PromptProfile object is a custom (user-persona) main surface built by
    # prompts/profiles.custom_profile: the persona keeps Austere's base
    # interactive-agent identity, replaces the react role+safety layers, and
    # keeps the other framework contracts — which the constructor enforces as
    # whole layers, exactly once (see _validate_prompt_profile), so any
    # hand-built profile must carry them as the factory emits them. Plan mode
    # adds a runtime reminder without switching this resident identity.
    prompt_profile: Literal["react", "explorer"] | PromptProfile = "react"
    instructions: InstructionBundle | None = None
    instruction_cwd: str | Path | None = None
    autosave: bool = False
    run_store_path: str | Path = field(default_factory=lambda: Path.home() / ".austere")
    memory_enabled: bool = True
    memory_root: str | Path | None = None
    # Global skill tier, scanned in order (a later root overrides an earlier
    # same-named skill). None = ~/.austere/skills.
    global_skill_roots: Sequence[str | Path] | None = None
    # Skills surface: gates the skill tool registration AND the Available
    # Skills manifest layer together (same-birth-same-death — a manifest
    # without the tool, or the tool without the manifest, would each be a
    # capability lie). Subagent runtimes disable it: skill bodies routinely
    # instruct write/execute actions a read-only surface cannot perform.
    skills_enabled: bool = True
    run_store: RunStore | None = None
    tool_journal: ToolInvocationJournal | None = None
    resume_command_base: tuple[str, ...] = ("austere",)
    # Reviewer model for the command safety review (auto_edits mode).
    # Accepts a resolved config dict or a zero-arg callable resolved lazily on
    # first review, so a missing reviewer API key degrades to `unavailable` at
    # review time instead of failing sessions that never trigger a review.
    # None = fall back to the main llm_config (a separate lazily-built client
    # instance, never the live session client).
    safety_review_llm_config: dict | Callable[[], dict | None] | None = None
    safety_review_timeout: float | None = None
    web_fetch_llm_config: dict | Callable[[], dict | None] | None = None
    web_fetch_timeout: float | None = None
    web_search_config: WebSearchConfig | None = None
    # Executor for the spawn tool (explore). None = the tool is not
    # registered; subagent runtimes are built with None, which is what caps
    # spawn nesting at one level.
    subagent_executor: SubagentExecutor | None = None
    # Background spawn capability (run_in_background + subagent_kill + the
    # completion-notification drain). Default OFF: backgrounding is only
    # honest when the frontend consumes notifications (the REPL's reminder
    # channels + wake doorbell). A one-shot SDK ask() would otherwise get a
    # spawn confirmation, then cancel the exploration at close(); headless
    # embedders may opt in knowing completions surface only at the next
    # turn's begin_turn. With this off, every explore call runs on the
    # caller's await chain and the tool surface carries no background
    # promise.
    subagent_background: bool = False
    # Only enabled by a frontend that consumes idle reminder wakeups.
    reminder_tools: bool = False
    # Append the current local time as a no-carry runtime reminder behind each
    # user message, wake opening, steer, and summary. Default OFF for direct
    # construction; the CLI/SDK assembly resolves it (setting.json
    # context.time_reminder, default on). Explorer runtimes keep it off.
    time_reminder: bool = False
    # Concurrency cap for background spawns; a spawn over the cap returns an
    # error tool result (no queueing). Overridable via setting.json subagent
    # section (see app/subagent.py defaults).
    subagent_max_concurrent: int = 8
    # Strict git scope for unattended runtimes: escalate when the discovered
    # repository root lies outside the workspace (see GitToolset).
    git_confine_to_workspace: bool = False
    # Whether read_file may deliver image files as vision input. Gated twice:
    # this flag wires the capability closure at assembly time, and the closure
    # itself reports the resolved model capability vision=True at call time —
    # so the gate follows the live LLM instance, not a captured snapshot.
    # Subagent runtimes set False: their image artifacts could never reach the
    # parent's context, and the explorer model has no declared vision.
    tool_vision: bool = True
    # PolicySet is built eagerly so the frontend can share it (e.g. Shift+Tab
    # cycling `policy.approval_mode` must update the same instance the
    # ToolExecutor consults).
    policy: PolicySet = field(default_factory=build_default_tool_policy)

    def __post_init__(self) -> None:
        self._validate_prompt_profile()
        self._validate_explorer_surface()

    def _validate_prompt_profile(self) -> None:
        """Reject custom profile objects that shadow a reserved profile name
        or drop the framework contract layers.

        The runtime-side gate of the reserved-name double gate (the settings
        parser is the other): SDK text and directly constructed runtimes never
        pass through settings validation. Framework stage names stay reserved;
        an "explorer" object must not wear the explorer name while skipping
        `_validate_explorer_surface`'s read-only requirements.

        The layer check enforces structurally what the field's type only
        describes: a custom main surface is custom in its persona, and the
        framework contract layers must reach the model verbatim, exactly once.
        Checking whole layers (not just their names) is what makes that a
        guarantee — a same-named layer carrying other text, another role, or
        another priority would leave the runtime's own protocols undeclared
        while looking well-formed. What the gate does NOT do is police the rest
        of the profile: extra layers are no more constrained than the persona
        text itself, which replaces the react safety layer by design. Same
        fail-instead-of-degrade posture as `_validate_explorer_surface`."""
        if not isinstance(self.prompt_profile, PromptProfile):
            return
        if self.prompt_profile.name in RESERVED_PROFILE_NAMES:
            raise ValueError(
                f"custom prompt_profile name {self.prompt_profile.name!r} is reserved; "
                f"reserved names: {sorted(RESERVED_PROFILE_NAMES)}"
            )
        violations = contract_layer_violations(self.prompt_profile)
        if violations:
            raise ValueError(
                f"custom prompt_profile {self.prompt_profile.name!r} does not carry framework contract layers "
                f"{list(violations)} verbatim exactly once (missing, altered, or duplicated); "
                f"build it with austere.core.prompts.profiles.custom_profile"
            )

    def _validate_explorer_surface(self) -> None:
        """Fail closed on prompt/surface contradictions, at the constructor.

        The explorer profile claims a read-only, spawnless surface. Risk
        subsetting alone cannot honor that claim: skill/task tools are SAFE
        and bash_output is READS_FS. Assembly omits plan tools structurally;
        requiring plan_mode_tool=False also rejects an entry configuration
        that contradicts this profile instead of silently ignoring it.
        Enforced here — not only in the headless factory — so directly
        constructed runtimes honor the same configuration contract. Same
        fail-instead-of-degrade posture as an explicit ``--tool-mode
        sandbox`` without a backend."""
        if self.prompt_profile != "explorer":
            return
        problems: list[str] = []
        selection = self.tool_selection
        if (
            selection is None
            or selection.allow_risks is None
            or not selection.allow_risks <= {RiskLevel.SAFE, RiskLevel.READS_FS}
        ):
            problems.append("a tool_selection whose allow_risks is a subset of {SAFE, READS_FS}")
        else:
            stray = [
                name
                for name, risk in (
                    ("bash_output", RiskLevel.READS_FS),
                    *((task_name, RiskLevel.SAFE) for task_name in sorted(TASK_TOOL_NAMES)),
                )
                if selection.allows_name_risk(name, risk)
            ]
            if stray:
                problems.append(f"a tool_selection that removes {', '.join(stray)}")
        if self.plan_mode_tool:
            problems.append("plan_mode_tool=False (plan entry contradicts the explorer profile)")
        if self.memory_enabled:
            problems.append("memory_enabled=False")
        if self.skills_enabled:
            problems.append("skills_enabled=False")
        if self.subagent_executor is not None:
            problems.append("no subagent_executor (nesting stays structurally capped)")
        if self.tool_vision:
            problems.append("tool_vision=False (image artifacts cannot reach the parent's context)")
        if self.reminder_tools:
            problems.append("reminder_tools=False (explorers cannot schedule reminders)")
        if self.extra_tool_providers:
            problems.append("no extra_tool_providers (explorers keep the first-party read-only surface)")
        if problems:
            raise ValueError(
                "prompt_profile='explorer' claims a read-only, spawnless surface and requires: " + "; ".join(problems)
            )

    def effective_tool_mode(self) -> str:
        return self.mcp_mode or self.tool_mode

    def execution_tools_enabled(self) -> bool:
        # Predicted from the static selection (bash/shell register with
        # RUNS_CODE and FilteredToolProvider filters on static risk), so the
        # environment instruction's shell facts follow the actual listing —
        # a read-only tool_selection surface must not describe a shell
        # environment it cannot touch. Needs no executor, so it is valid
        # before start(), when the instruction bundle first resolves.
        if self.tool_selection is None or self.tool_selection.is_empty():
            return True
        return self.tool_selection.allows_name_risk(execution_tool_name(), RiskLevel.RUNS_CODE)
