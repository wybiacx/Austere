from __future__ import annotations

import argparse
from pathlib import Path

from austere.core.context.runtime_reminders import RuntimeReminder, runtime_reminder_message
from austere.core.context.token_counter import TiktokenCounter
from austere.core.instructions import resolve_instructions, runtime_instruction_sources
from austere.core.llm.messages import LLMMessage, TextBlock
from austere.core.prompts.assembler import PromptAssembler
from austere.core.prompts.catalog import COMPACT_TASK_MESSAGE, PLAN_MODE_BEHAVIOR_PROMPT, PLAN_STATE_HEADER
from austere.core.prompts.profiles import (
    custom_profile,
    explorer_profile,
    react_profile,
)
from austere.core.tools.assembly import (
    FILESYSTEM_READ_TOOLS,
    FILESYSTEM_WRITE_TOOLS,
    GIT_TOOL_NAMES,
    TASK_TOOL_NAMES,
    WEB_TOOL_NAMES,
    first_party_tool_instruction_sources,
)
from austere.core.tools.implementations.plan_mode import plan_mode_tool_instruction
from austere.core.tools.implementations.shell import execution_tool_name
from austere.core.tools.implementations.subagent import subagent_tool_instruction

# Listed tool names per surface, mirroring what each runtime surface
# actually lists: the main agent retains its tools during planning; the
# explorer subagent has read/git only. Explicit sets avoid constructing a runtime.
REACT_TOOL_NAMES = (
    frozenset({"ask_user_question", execution_tool_name()})
    | FILESYSTEM_READ_TOOLS
    | FILESYSTEM_WRITE_TOOLS
    | GIT_TOOL_NAMES
    | WEB_TOOL_NAMES
    | TASK_TOOL_NAMES
)
EXPLORER_TOOL_NAMES = FILESYSTEM_READ_TOOLS | GIT_TOOL_NAMES


def build_inventory(
    *,
    workspace: Path,
    tool_mode: str,
    execution_tools_enabled: bool,
    prompt_file: Path | None = None,
) -> list[tuple[str, int]]:
    counter = TiktokenCounter()
    runtime_layers = resolve_instructions(
        runtime_instruction_sources(
            cwd=workspace,
            tool_mode=tool_mode,
            workspaces=[workspace],
            execution_tools_enabled=execution_tools_enabled,
        )
    ).layers
    react_instructions = resolve_instructions(
        (
            *runtime_layers,
            *first_party_tool_instruction_sources(REACT_TOOL_NAMES, sandboxed=tool_mode != "host"),
            # Injected conditionally by the runtime (only when the spawn tool
            # is registered), which is the default main-agent surface — added
            # here explicitly so its token cost stays visible.
            subagent_tool_instruction(),
            plan_mode_tool_instruction(),
        )
    )
    # The explorer row mirrors the spawn surface (app/subagent.py): always
    # host mode with execution facts off, no memory/skills layers, read/git
    # guidance only — independent of this script's --tool-mode flags.
    explorer_instructions = resolve_instructions(
        (
            *runtime_instruction_sources(
                cwd=workspace,
                tool_mode="host",
                workspaces=[workspace],
                execution_tools_enabled=False,
            ),
            *first_party_tool_instruction_sources(EXPLORER_TOOL_NAMES),
        )
    )
    rows = [
        ("react", _profile_tokens(react_profile(), react_instructions.layers, counter)),
        (
            "plan_reminder",
            counter.count(
                [
                    runtime_reminder_message(
                        [
                            RuntimeReminder(
                                name="plan_state",
                                content=f"{PLAN_STATE_HEADER}\nMode: planning\nTask: example task\n"
                                f"Plan file: (not written yet)\n{PLAN_MODE_BEHAVIOR_PROMPT}",
                                carry=False,
                            )
                        ]
                    )
                ]
            ),
        ),
        ("explorer", _profile_tokens(explorer_profile(), explorer_instructions.layers, counter)),
        ("compact", counter.count([LLMMessage(role="user", content=[TextBlock(COMPACT_TASK_MESSAGE)])])),
    ]
    if prompt_file is not None:
        # The custom face reuses the react instruction band: a custom persona
        # replaces prompt layers, not the tool surface. Missing/empty files
        # fail loudly (read_text / custom_profile), matching the runtime's
        # fail-closed preset resolution.
        custom = custom_profile(prompt_file.read_text(encoding="utf-8"), source=str(prompt_file))
        rows.append(("custom", _profile_tokens(custom, react_instructions.layers, counter)))
    return rows


def _profile_tokens(profile, instruction_layers, counter: TiktokenCounter) -> int:
    messages = PromptAssembler(profile).render_profile_messages(extra_layers=instruction_layers)
    return counter.count(messages)


def main() -> int:
    parser = argparse.ArgumentParser(description="Print approximate token counts for Austere prompt profiles.")
    parser.add_argument(
        "--workspace",
        type=Path,
        default=Path.cwd(),
        help="Workspace used for runtime instructions and project guidance.",
    )
    parser.add_argument(
        "--tool-mode",
        choices=("host", "sandbox"),
        default="host",
        help="Tool mode to reflect in runtime instructions.",
    )
    parser.add_argument(
        "--no-execution-tools",
        action="store_true",
        help="Omit shell environment details from runtime instructions.",
    )
    parser.add_argument(
        "--prompt-file",
        type=Path,
        default=None,
        help="Render an additional 'custom' row for a custom persona markdown file.",
    )
    args = parser.parse_args()

    rows = build_inventory(
        workspace=args.workspace.expanduser().resolve(strict=False),
        tool_mode=args.tool_mode,
        execution_tools_enabled=not args.no_execution_tools,
        prompt_file=args.prompt_file.expanduser() if args.prompt_file is not None else None,
    )
    width = max(len(name) for name, _tokens in rows)
    for name, tokens in rows:
        print(f"{name:<{width}}  {tokens:>6} tokens")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
