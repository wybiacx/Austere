"""slash 屏列表族：/messages /summary /tools /runs /stats。"""

from __future__ import annotations

from datetime import datetime

from rich.padding import Padding
from rich.text import Text

from austere.app.views import (
    MessagesView,
    RunsView,
    StatsView,
    SummaryView,
    ToolsView,
)
from austere.tui.console import get_console
from austere.tui.layout import LABEL_SEP, key_value_lines, section_rule
from austere.tui.markdown import CompactMarkdown


def print_messages(view: MessagesView) -> None:
    console = get_console()
    console.print()
    console.print(section_rule(f"history{LABEL_SEP}{len(view.items)} items"))

    for item in view.items:
        prefix = Text(f"[{item.index}] ", style="muted")
        if item.kind == "summary":
            body = Text(item.text, style="body")
            console.print(prefix + Text("summary", style="warning") + Text("  ") + body)
        elif item.kind == "tool_result":
            line = Text()
            line.append(f"tool {item.tool_name}", style="tool")
            line.append("  ")
            line.append(f"status={item.tool_status}", style="muted")
            line.append("  ")
            line.append(item.text, style="body")
            console.print(prefix + line)
        elif item.kind == "artifact":
            console.print(prefix + Text("artifact  ", style="accent") + Text(item.artifact_summary, style="body"))
        elif item.kind == "eviction":
            console.print(prefix + Text(item.text, style="muted"))
        elif item.kind == "message":
            if item.tool_names:
                console.print(
                    prefix + Text("assistant → tools  ", style="tool") + Text(str(list(item.tool_names)), style="muted")
                )
            else:
                role_style = "accent" if item.role == "user" else "body"
                console.print(prefix + Text(f"{item.role}  ", style=role_style) + Text(item.text, style="body"))
    console.print(section_rule())
    console.print()


def print_summary(view: SummaryView) -> None:
    console = get_console()
    if not view.has_summary:
        console.print(Text("no summary yet.", style="muted"))
        console.print()
        return
    console.print()
    console.print(section_rule(f"summary{LABEL_SEP}id={view.summary_id}"))
    console.print(CompactMarkdown(view.text))
    console.print(section_rule())
    console.print()


def print_tools(view: ToolsView) -> None:
    console = get_console()
    console.print()
    console.print(section_rule(f"tools{LABEL_SEP}{len(view.tools)}"))
    for tool in view.tools:
        line = Text()
        line.append(tool.name, style="tool.name")
        line.append("  ")
        line.append(f"provider={tool.provider}", style="muted")
        line.append("  ")
        line.append(f"risk={tool.risk}", style="muted")
        console.print(line)
        console.print(Padding(Text(tool.description, style="body"), (0, 0, 0, 2)))
    console.print(section_rule())
    console.print()


def print_runs(view: RunsView) -> None:
    console = get_console()
    console.print()
    console.print(section_rule(f"runs{LABEL_SEP}{len(view.runs)}"))
    if not view.runs:
        console.print(Text("no saved runs.", style="muted"))
    for index, run in enumerate(view.runs):
        if index:
            console.print(section_rule())
        pairs = [
            ("run", run.run_id),
            ("graph", run.graph_name),
            ("status", run.status),
            ("node", run.current_node),
            ("updated", _format_time(run.updated_at)),
        ]
        if run.summary:
            pairs.append(("summary", run.summary))
        if run.workspace:
            pairs.append(("workspace", run.workspace))
        if run.error:
            pairs.append(("error", run.error))
        console.print(key_value_lines(pairs, key_style="muted", val_style="body"))
    console.print(section_rule())
    console.print()


def print_stats(view: StatsView) -> None:
    console = get_console()
    pairs = [
        ("run", view.run_id),
        ("steps", str(view.steps)),
        ("history items", str(view.history_items)),
        ("artifacts", str(view.artifacts)),
        ("summaries", str(view.summaries)),
        ("usage tokens", f"{view.total_tokens:,}"),
        (
            "last reported prompt tokens",
            f"{view.last_reported_prompt_tokens:,}" if view.last_reported_prompt_tokens is not None else "-",
        ),
        (
            "cache hit rate",
            _format_cache_hit_rate(view),
        ),
        (
            "context estimate",
            f"latest={view.context_tokens:,}  compact_at={view.compact_at_tokens:,}",
        ),
        (
            "context",
            f"budget={view.token_budget}  threshold={view.compact_threshold}",
        ),
    ]
    if view.context_overflow_tokens:
        pairs.append(("context overflow", f"{view.context_overflow_tokens:,}"))
    if view.node_timings:
        for row in view.node_timings:
            pairs.append(
                (
                    f"node{LABEL_SEP}{row.node_id}",
                    f"{row.count}×{LABEL_SEP}total {_format_duration_ms(row.total_ms)}"
                    f"{LABEL_SEP}avg {_format_duration_ms(row.avg_ms)}{LABEL_SEP}max {_format_duration_ms(row.max_ms)}",
                )
            )
    elif view.steps_by_node:
        pairs.append(("steps by node", str(view.steps_by_node)))

    console.print()
    console.print(section_rule("stats"))
    console.print(key_value_lines(pairs, key_style="muted", val_style="body"))
    console.print(section_rule())
    console.print()


def _format_duration_ms(ms: int) -> str:
    if ms < 10_000:
        return f"{ms}ms"
    return f"{ms / 1000:.1f}s"


def _format_cache_hit_rate(view: StatsView) -> str:
    if view.cache_hit_rate is None:
        return "-"
    return (
        f"{view.cache_hit_rate:.1%}  "
        f"hit={view.cache_hit_tokens:,}  miss={view.cache_miss_tokens:,}  write={view.cache_write_tokens:,}"
    )


def _format_time(ts: float) -> str:
    if ts <= 0:
        return "-"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
