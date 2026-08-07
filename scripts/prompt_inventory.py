from __future__ import annotations

import argparse
from pathlib import Path

from austere.core.context.token_counter import TiktokenCounter
from austere.core.instructions import resolve_instructions, runtime_instruction_sources
from austere.core.prompts.assembler import PromptAssembler
from austere.core.prompts.profiles import compact_profile, planner_profile, react_profile
from austere.core.tools.assembly import (
    react_execution_tool_instruction_sources,
    shared_first_party_tool_instruction_sources,
)
from austere.core.tools.implementations.subagent import subagent_tool_instruction


def build_inventory(
    *,
    workspace: Path,
    tool_mode: str,
    execution_tools_enabled: bool,
) -> list[tuple[str, int]]:
    counter = TiktokenCounter()
    shared_instructions = resolve_instructions(
        (
            *runtime_instruction_sources(
                cwd=workspace,
                tool_mode=tool_mode,
                workspaces=[workspace],
                execution_tools_enabled=execution_tools_enabled,
            ),
            *shared_first_party_tool_instruction_sources(),
        )
    )
    react_instructions = resolve_instructions(
        (
            *shared_instructions.layers,
            *react_execution_tool_instruction_sources(sandboxed=tool_mode != "host"),
            # Injected conditionally by the runtime (only when the spawn tool
            # is registered), which is the default main-agent surface — added
            # here explicitly so its token cost stays visible.
            subagent_tool_instruction(),
        )
    )
    return [
        ("react", _profile_tokens(react_profile(), react_instructions.layers, counter)),
        ("planner", _profile_tokens(planner_profile(), shared_instructions.layers, counter)),
        ("compact", _profile_tokens(compact_profile(), (), counter)),
    ]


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
    args = parser.parse_args()

    rows = build_inventory(
        workspace=args.workspace.expanduser().resolve(strict=False),
        tool_mode=args.tool_mode,
        execution_tools_enabled=not args.no_execution_tools,
    )
    width = max(len(name) for name, _tokens in rows)
    for name, tokens in rows:
        print(f"{name:<{width}}  {tokens:>6} tokens")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
