from __future__ import annotations

import pytest

from austere.core.context.builders.adaptive import AdaptiveHistoryBuilder
from austere.core.context.memory_store import MemoryStore
from austere.core.instructions import resolve_instructions, static_instruction
from austere.core.prompts.catalog import REACT_FINAL_ANSWER_PROMPT, REACT_SAFETY_PROMPT
from austere.core.prompts.profiles import react_profile


def test_resolve_instructions_turns_static_sources_into_prompt_layers():
    bundle = resolve_instructions(
        [
            static_instruction(
                "project",
                "Project rule: keep CLI stable.",
                priority=80,
                source="AGENTS.md",
                tags=frozenset({"project"}),
            )
        ],
        metadata={"workspace": "/repo"},
    )

    assert bundle.metadata == {"workspace": "/repo"}
    assert len(bundle.layers) == 1
    layer = bundle.layers[0]
    assert layer.name == "instructions.project"
    assert layer.role == "system"
    assert layer.content == "Project rule: keep CLI stable."
    assert layer.priority == 80
    assert layer.source == "AGENTS.md"
    assert layer.tags == frozenset({"instructions", "static", "project"})


@pytest.mark.asyncio
async def test_adaptive_builder_injects_instruction_layers_before_history():
    bundle = resolve_instructions(
        [
            static_instruction(
                "project",
                "Project rule: keep CLI stable.",
                priority=55,
                source="AGENTS.md",
                tags=frozenset({"project"}),
            )
        ]
    )
    builder = AdaptiveHistoryBuilder(
        token_budget=10000,
        prompt_profile=react_profile(),
        instruction_layers=bundle.layers,
    )
    store = MemoryStore()
    store.append_message({"role": "user", "content": "hello"})

    window = await builder.build(store, node_id="llm", run_id="run")

    assert len([message for message in window.messages if message["role"] == "system"]) == 1
    system = window.messages[0]["content"]
    assert system.index(REACT_SAFETY_PROMPT) < system.index("Project rule: keep CLI stable.")
    assert system.index("Project rule: keep CLI stable.") < system.index(REACT_FINAL_ANSWER_PROMPT)
    assert window.messages[1] == {"role": "user", "content": "hello"}
