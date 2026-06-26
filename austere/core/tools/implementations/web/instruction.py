from __future__ import annotations

WEB_TOOLS_PRIORITY = 60

_WEB_TOOLS_GUIDANCE = """\
Web tools (web_search and web_fetch are available):
- Use web_search for discovery and web_fetch when reading a known URL as
  Markdown.
- If web_fetch returns a Notice that little readable content was extracted,
  prefer a raw/API endpoint for that same resource before using broad search.
- For current or recently changed topics, use the current date and timezone
  from the environment to frame search queries when helpful, and compare result
  dates before answering."""


def web_tools_instruction(*, priority: int = WEB_TOOLS_PRIORITY):
    from austere.core.instructions.model import InstructionSource

    return InstructionSource(
        name="web_tools",
        content=_WEB_TOOLS_GUIDANCE,
        priority=priority,
        source="runtime.web_tools",
        tags=frozenset({"web", "runtime"}),
    )
