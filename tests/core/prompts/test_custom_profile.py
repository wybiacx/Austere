"""Structural tests for the custom (user-persona) main-surface profile.

The custom profile's contract: Austere's interactive-agent identity survives,
the persona layer replaces the react role+safety layers wholesale, the other
framework contract layers survive, the instruction band keeps its relative
position, and reserved profile names are rejected fail-closed.
"""

from __future__ import annotations

import pytest

from austere.core.prompts.assembler import PromptAssembler
from austere.core.prompts.catalog import (
    AUSTERE_IDENTITY_PROMPT,
    PLAN_SYSTEM_PROMPT,
    REACT_PRINCIPLES_PROMPT,
    REACT_TOOL_USE_PROMPT,
    REACT_TURN_ENDING_PROMPT,
    RUNTIME_REMINDER_CONTRACT_PROMPT,
    TOOL_DENIAL_CONTRACT_PROMPT,
)
from austere.core.prompts.model import PromptLayer
from austere.core.prompts.profiles import RESERVED_PROFILE_NAMES, custom_profile
from scripts.prompt_inventory import build_inventory
from tests.helpers.llm_messages import llm_text

PERSONA = "You are a careful technical writer. Answer in plain prose."


def test_custom_profile_keeps_contract_layers_around_the_persona():
    assembler = PromptAssembler(custom_profile(PERSONA, name="writer", source="/tmp/writer.md"))

    assert [layer.name for layer in assembler.ordered_layers()] == [
        "austere.identity",
        "custom.persona",
        "custom.runtime_reminders",
        "custom.tool_use",
        "custom.tool_denials",
        "custom.turn_ending",
    ]
    assert [
        (message.role, llm_text(message)) for message in assembler.render_profile_messages(merge_adjacent_roles=False)
    ] == [
        ("system", AUSTERE_IDENTITY_PROMPT),
        ("system", PERSONA),
        ("system", RUNTIME_REMINDER_CONTRACT_PROMPT),
        ("system", REACT_TOOL_USE_PROMPT),
        ("system", TOOL_DENIAL_CONTRACT_PROMPT),
        ("system", REACT_TURN_ENDING_PROMPT),
    ]


def test_custom_profile_names_and_sources_identify_the_preset():
    profile = custom_profile(PERSONA, name="writer", source="/tmp/writer.md")

    assert profile.name == "writer"
    assert profile.layers[0].content == "You are Austere, an interactive AI agent."
    assert profile.layers[1].source == "/tmp/writer.md"
    # The SDK text channel uses the defaults.
    assert custom_profile(PERSONA).name == "custom"


def test_custom_profile_places_instruction_band_before_turn_ending():
    # Same relative placement as the react surface: the instruction band
    # (environment 52, project 55, tool guidance 58-65) lands between the
    # denial contract and the turn-ending layer.
    extra = (
        PromptLayer(
            name="instructions.project",
            role="system",
            content="Project rules.",
            priority=55,
            source="AGENTS.md",
        ),
    )

    names = [layer.name for layer in PromptAssembler(custom_profile(PERSONA)).ordered_layers(extra_layers=extra)]

    assert names == [
        "austere.identity",
        "custom.persona",
        "custom.runtime_reminders",
        "custom.tool_use",
        "custom.tool_denials",
        "instructions.project",
        "custom.turn_ending",
    ]


@pytest.mark.parametrize("reserved", sorted(RESERVED_PROFILE_NAMES))
def test_custom_profile_rejects_reserved_names(reserved):
    with pytest.raises(ValueError, match="reserved"):
        custom_profile(PERSONA, name=reserved)


@pytest.mark.parametrize("content", ["", "   \n\t  "])
def test_custom_profile_rejects_empty_persona(content):
    with pytest.raises(ValueError, match="empty"):
        custom_profile(content)


def test_denial_contract_fragment_is_shared_verbatim_across_surfaces():
    # Concept integrity: the denied-action hard constraint has one definition
    # point. React and the planner embed it inline; the custom surface carries
    # it as its own layer because the persona replaces the principles layer
    # that is its react home.
    from austere.core.prompts import catalog

    fragment = catalog._DENIED_ACTION_HARD_CONSTRAINT
    assert fragment in REACT_PRINCIPLES_PROMPT
    assert fragment in PLAN_SYSTEM_PROMPT
    assert fragment in TOOL_DENIAL_CONTRACT_PROMPT


def test_prompt_inventory_renders_custom_face_only_on_request(tmp_path):
    (tmp_path / "AGENTS.md").write_text("Project rule: keep prompt inventory stable.", encoding="utf-8")
    prompt_file = tmp_path / "writer.md"
    prompt_file.write_text(PERSONA, encoding="utf-8")

    default_rows = dict(build_inventory(workspace=tmp_path, tool_mode="host", execution_tools_enabled=True))
    custom_rows = dict(
        build_inventory(
            workspace=tmp_path,
            tool_mode="host",
            execution_tools_enabled=True,
            prompt_file=prompt_file,
        )
    )

    assert "custom" not in default_rows
    assert isinstance(custom_rows["custom"], int) and custom_rows["custom"] > 0
