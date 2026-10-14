"""Fixtures shared by several tests/app modules (opt-in by name, not autouse)."""

from __future__ import annotations

import pytest


@pytest.fixture
def clean_env(monkeypatch):
    # Strip env vars that the resolver layers on top of file params, so file
    # behavior can be asserted in isolation.
    for name in (
        "DEEPSEEK_API_KEY",
        "DEEPSEEK_BASE_URL",
        "DEEPSEEK_THINKING_TYPE",
        "DEEPSEEK_REASONING_EFFORT",
        "OPENROUTER_API_KEY",
        "OPENROUTER_BASE_URL",
        "OPENROUTER_REASONING_EFFORT",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_BASE_URL",
        "ANTHROPIC_EFFORT",
        "ANTHROPIC_THINKING_TYPE",
        "ANTHROPIC_MAX_TOKENS",
    ):
        monkeypatch.delenv(name, raising=False)
