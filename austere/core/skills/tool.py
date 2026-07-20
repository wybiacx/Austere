from __future__ import annotations

from austere.core.skills.loader import load_skill_body, render_skill_body
from austere.core.skills.registry import SkillRegistry
from austere.core.tools.contracts.provider import RiskLevel, ToolCategory
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.providers.local import LocalToolProvider

SKILL_TOOL_NAME = "skill"

SKILL_TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {
            "type": "string",
            "description": "The name of the skill to load (as listed in Available Skills).",
        },
    },
    "required": ["name"],
}

SKILL_TOOL_DESCRIPTION = (
    "Load a skill's full instructions on demand. Skills are listed in the "
    "'Available Skills' section of your context. When a task matches a skill, "
    "call this with the skill name; the returned text is your operating manual "
    "for that task. Do not call this again for a skill whose full instructions "
    "are already available in the current context, unless the user asks to reload "
    "it, the skill may have changed, the previous load failed, or the needed "
    "instructions are no longer present. The result may list bundled files you can "
    "read with read_file or run with bash."
)


def build_skill_provider(registry: SkillRegistry) -> LocalToolProvider:
    provider = LocalToolProvider(provider_name="first_party")

    def skill(name: str) -> ToolResult:
        descriptor = registry.get(name)
        if descriptor is None:
            available = ", ".join(d.name for d in registry.descriptors()) or "(none)"
            return ToolResult(
                status="error",
                text=f"unknown skill '{name}'.\nHint: available skills: {available}",
            )
        try:
            loaded = load_skill_body(descriptor)
        except (OSError, UnicodeDecodeError) as exc:
            return ToolResult(
                status="error",
                text=f"failed to read skill '{name}': {exc}. Try /skill reload.",
            )
        return ToolResult(status="ok", text=render_skill_body(loaded))

    provider.register(
        SKILL_TOOL_NAME,
        SKILL_TOOL_DESCRIPTION,
        SKILL_TOOL_SCHEMA,
        skill,
        risk=RiskLevel.SAFE,
        category=ToolCategory.BUILTIN,
    )
    return provider
