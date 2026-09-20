from __future__ import annotations

WEB_TOOLS_PRIORITY = 62

_WEB_TOOLS_GUIDANCE = """\
Web tools (web_search and web_fetch are available):
- Use web_search for discovery and web_fetch(query, url) for a self-contained
  question about a known page or network text source. An independent reader
  sees only this query and source, not your conversation or tools.
- The page is cached within the run, including after resume: another query
  reuses the same material and fetch time. Answers are generated separately.
- Use the returned answer and source URL. Respect any reported limitations;
  partial reading cannot establish absence from the whole source.
  PDFs, images and local files are unsupported.
- If little text is extracted, try a text/raw endpoint for the same source.
- For current or recently changed topics, frame queries with the current date
  and timezone from the environment and compare result dates before answering."""


def web_tools_instruction(*, priority: int = WEB_TOOLS_PRIORITY):
    from austere.core.instructions.model import InstructionSource

    return InstructionSource(
        name="web_tools",
        content=_WEB_TOOLS_GUIDANCE,
        priority=priority,
        source="runtime.web_tools",
        tags=frozenset({"web", "runtime"}),
    )
