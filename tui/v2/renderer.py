"""Static screens for v2 REPL: banner, help, /messages, /stats, /tools, /summary."""

from __future__ import annotations

from typing import Any

from rich.console import Group
from rich.markdown import Markdown
from rich.padding import Padding
from rich.text import Text

from tui.v2.console import get_console
from tui.v2.layout import key_value_lines, section_rule
from tui.v2.theme import GLYPHS


def print_banner(
    agent_type: str,
    provider: str,
    model: str,
    *,
    mcp: bool = False,
) -> None:
    console = get_console()
    title = Text()
    title.append("agentic", style="banner.title")
    title.append(f"  {GLYPHS['label_sep']}  ", style="muted")
    title.append(agent_type, style="muted")
    if mcp:
        title.append(f"  {GLYPHS['label_sep']}  ", style="muted")
        title.append("mcp", style="muted")

    meta = Text()
    meta.append(f"{provider}", style="banner.meta")
    meta.append(f"  {GLYPHS['label_sep']}  ", style="muted")
    meta.append(model, style="banner.meta")

    hint = Text(
        "/help for commands  ·  /exit to quit  ·  shift+tab toggles approval",
        style="muted",
    )

    console.print()
    console.print(section_rule("agentic · v2"))
    console.print(Padding(title, (0, 0, 0, 0)))
    console.print(Padding(meta, (0, 0, 0, 0)))
    console.print(Padding(hint, (1, 0, 0, 0)))
    console.print(section_rule())
    console.print()


def print_help() -> None:
    console = get_console()
    rows = [
        ("/exit, /quit", "exit the repl"),
        ("/messages", "print memory items"),
        ("/clear", "clear conversation"),
        ("/stats", "run / step / token stats"),
        ("/compact", "force compact next turn"),
        ("/summary", "print latest summary"),
        ("/tools", "list available tools"),
        ("/approval", "toggle manual/auto approval (shift+tab)"),
    ]
    console.print()
    console.print(section_rule("commands"))
    console.print(key_value_lines(rows, key_style="accent", val_style="muted"))
    console.print(section_rule())
    console.print()


def print_messages(memory: Any) -> None:
    from core_v2.context.memory_store import ItemKind

    console = get_console()
    items = list(memory.items())
    console.print()
    console.print(section_rule(f"memory · {len(items)} items"))

    for i, item in enumerate(items):
        prefix = Text(f"[{i}] ", style="muted")
        if item.kind == ItemKind.SUMMARY:
            body = Text(str(item.content)[:300], style="body")
            console.print(prefix + Text("summary", style="warning") + Text("  ") + body)
        elif item.kind == ItemKind.TOOL_RESULT:
            obs = item.content
            line = Text()
            line.append(f"tool {obs.tool_name}", style="tool")
            line.append("  ")
            line.append(f"status={obs.result.status}", style="muted")
            line.append("  ")
            line.append((obs.result.text or "")[:200], style="body")
            console.print(prefix + line)
        elif item.kind == ItemKind.ARTIFACT:
            console.print(
                prefix
                + Text("artifact  ", style="accent")
                + Text(item.content.summary()[:200], style="body")
            )
        elif item.kind == ItemKind.MESSAGE:
            content = item.content
            role = content.get("role", "")
            tc = content.get("tool_calls")
            if tc:
                names = [t["function"]["name"] for t in tc]
                console.print(
                    prefix
                    + Text("assistant → tools  ", style="tool")
                    + Text(str(names), style="muted")
                )
            else:
                text = str(content.get("content", ""))[:300]
                role_style = "accent" if role == "user" else "body"
                console.print(
                    prefix
                    + Text(f"{role}  ", style=role_style)
                    + Text(text, style="body")
                )
    console.print(section_rule())
    console.print()


def print_summary(memory: Any) -> None:
    console = get_console()
    latest = memory.latest_summary()
    if latest is None:
        console.print(Text("no summary yet.", style="muted"))
        console.print()
        return
    console.print()
    console.print(section_rule(f"summary · id={latest.id}"))
    console.print(Markdown(str(latest.content)))
    console.print(section_rule())
    console.print()


def print_tools(runtime: Any) -> None:
    console = get_console()
    definitions = runtime.executor.provider.list()
    console.print()
    console.print(section_rule(f"tools · {len(definitions)}"))
    for d in definitions:
        line = Text()
        line.append(d.name, style="tool.name")
        line.append("  ")
        line.append(f"provider={d.provider or '-'}", style="muted")
        line.append("  ")
        line.append(f"risk={d.risk.value}", style="muted")
        console.print(line)
        console.print(Padding(Text(d.description, style="body"), (0, 0, 0, 2)))
    console.print(section_rule())
    console.print()


def print_stats(runtime: Any) -> None:
    from core_v2.context.memory_store import ItemKind

    console = get_console()
    run = runtime.run
    steps = run.state.steps
    artifacts = run.artifacts.list()
    summary_count = sum(1 for _ in runtime.memory.items(kind=ItemKind.SUMMARY))
    total_tokens = sum((step.usage.total_tokens if step.usage else 0) for step in steps)

    pairs = [
        ("run", run.id),
        ("steps", str(len(steps))),
        ("memory items", str(len(runtime.memory))),
        ("artifacts", str(len(artifacts))),
        ("summaries", str(summary_count)),
        ("tokens", f"{total_tokens:,}"),
        (
            "context",
            f"budget={runtime.token_budget}  threshold={runtime.compact_threshold}",
        ),
    ]
    if steps:
        by_node: dict[str, int] = {}
        for step in steps:
            by_node[step.node_id] = by_node.get(step.node_id, 0) + 1
        pairs.append(("steps by node", str(by_node)))

    console.print()
    console.print(section_rule("stats"))
    console.print(key_value_lines(pairs, key_style="muted", val_style="body"))
    console.print(section_rule())
    console.print()


def print_error(message: str) -> None:
    console = get_console()
    line = Text()
    line.append("error  ", style="danger")
    line.append(message, style="body")
    console.print(line)


def print_info(message: str) -> None:
    console = get_console()
    console.print(Text(message, style="muted"))


def print_blank() -> None:
    get_console().print()


def print_group(*renderables) -> None:
    get_console().print(Group(*renderables))
