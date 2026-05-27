import pytest

from core.tools.base import ToolRegistry

# ── tool helpers ────────────────────────────────────────────────────────────


def _echo(text: str) -> str:
    return text


ECHO_SCHEMA = {
    "type": "object",
    "properties": {"text": {"type": "string", "description": "Text to echo back."}},
    "required": ["text"],
}


def _add(a: float, b: float) -> str:
    return str(a + b)


ADD_SCHEMA = {
    "type": "object",
    "properties": {
        "a": {"type": "number", "description": "First number."},
        "b": {"type": "number", "description": "Second number."},
    },
    "required": ["a", "b"],
}


# ── shared fixtures ─────────────────────────────────────────────────────────


@pytest.fixture
def tool_registry():
    """A ToolRegistry with a few test tools registered."""
    r = ToolRegistry()
    r.register("echo", "Echo back the input text.", ECHO_SCHEMA, _echo)
    r.register("add", "Add two numbers.", ADD_SCHEMA, _add)
    return r


@pytest.fixture
def llm_config():
    """Minimal llm_config sufficient to construct any LLM via the factory."""
    return {
        "provider": "deepseek",
        "model_name": "deepseek-chat",
        "api_key": "sk-test",
    }


@pytest.fixture
def sample_tool_schemas(tool_registry):
    """The schemas list produced by the shared tool_registry."""
    return tool_registry.get_schemas()
