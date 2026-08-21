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
from austere.tui import messages
from austere.tui.console import get_console
from austere.tui.display import get_display
from austere.tui.layout import LABEL_SEP, count_phrase, format_duration, key_value_lines, section_rule
from austere.tui.markdown import CompactMarkdown


def print_messages(view: MessagesView) -> None:
    console = get_console()
    get_display().begin_screen()
    title = messages.text("screens.title.history")
    console.print(section_rule(f"{title}{LABEL_SEP}{count_phrase(len(view.items), 'item')}"))
    _print_raw_tool_names_note(console)

    for item in view.items:
        prefix = Text(f"[{item.index}] ", style="muted")
        if item.kind == "summary":
            body = Text(item.text, style="body")
            console.print(prefix + Text("summary", style="muted") + Text("  ") + body)
        elif item.kind == "tool_result":
            # Metadata reads as key=value throughout the slash screens (D10):
            # the tool's identity is a field like its status, not a word glued
            # to the kind.
            line = Text()
            line.append("tool", style="tool")
            line.append("  ")
            line.append(f"name={item.tool_name}", style="muted")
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
                # `tools=a,b` rather than an arrow plus a Python list repr: the
                # quotes and brackets were the language's, not this screen's.
                console.print(
                    prefix
                    + Text("assistant", style="tool")
                    + Text("  ")
                    + Text(f"tools={','.join(item.tool_names)}", style="muted")
                )
            else:
                role_style = "accent" if item.role == "user" else "body"
                console.print(prefix + Text(f"{item.role}  ", style=role_style) + Text(item.text, style="body"))
    console.print(section_rule())
    get_display().end_screen()


def print_summary(view: SummaryView) -> None:
    console = get_console()
    get_display().begin_screen()
    if not view.has_summary:
        console.print(Text(messages.text("screens.summary.empty"), style="muted"))
        get_display().end_screen()
        return
    title = messages.text("screens.title.summary")
    console.print(section_rule(f"{title}{LABEL_SEP}id={view.summary_id}"))
    console.print(CompactMarkdown(view.text))
    console.print(section_rule())
    get_display().end_screen()


def print_tools(view: ToolsView) -> None:
    console = get_console()
    get_display().begin_screen()
    title = messages.text("screens.title.tools")
    console.print(section_rule(f"{title}{LABEL_SEP}{len(view.tools)}"))
    _print_raw_tool_names_note(console)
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
    get_display().end_screen()


def print_runs(view: RunsView) -> None:
    console = get_console()
    get_display().begin_screen()
    title = messages.text("screens.title.runs")
    console.print(section_rule(f"{title}{LABEL_SEP}{len(view.runs)}"))
    if not view.runs:
        console.print(Text(messages.text("screens.runs.empty"), style="muted"))
    for index, run in enumerate(view.runs):
        if index:
            console.print(section_rule())
        pairs = [
            (_field("run"), run.run_id),
            (_field("graph"), run.graph_name),
            (_field("status"), run.status),
            (_field("node"), run.current_node),
            (_field("updated"), _format_time(run.updated_at)),
        ]
        if run.summary:
            pairs.append((_field("summary"), run.summary))
        if run.workspace:
            pairs.append((_field("workspace"), run.workspace))
        if run.error:
            pairs.append((_field("error"), run.error))
        console.print(key_value_lines(pairs, key_style="muted", val_style="body"))
    console.print(section_rule())
    get_display().end_screen()


def print_stats(view: StatsView) -> None:
    console = get_console()
    pairs = [
        (_field("run"), view.run_id),
        (_field("steps"), str(view.steps)),
        (_field("history_items"), str(view.history_items)),
        (_field("artifacts"), str(view.artifacts)),
        (_field("summaries"), str(view.summaries)),
        (_field("usage_tokens"), f"{view.total_tokens:,}"),
        (
            _field("last_prompt_tokens"),
            _format_last_prompt_tokens(view),
        ),
        (
            _field("cache_hit_rate"),
            _format_cache_hit_rate(view),
        ),
        (
            _field("context_estimate"),
            _format_context_estimate(view),
        ),
        (
            _field("context"),
            # 与上一行的 latest= / compact_at= 同为 token 计数，分隔写法必须一致：
            # 两行相邻且描述同一个预算，一个分组一个不分组读起来像两种量。
            # threshold 是比值不是计数，保持裸值。
            f"budget={view.token_budget:,}  threshold={view.compact_threshold}",
        ),
    ]
    if view.context_overflow_tokens:
        pairs.append((_field("context_overflow"), f"{view.context_overflow_tokens:,}"))
    if view.node_timings:
        for row in view.node_timings:
            timings = LABEL_SEP.join(
                (
                    f"{row.count}×",
                    messages.text("screens.stats.timing.total", value=format_duration(row.total_ms)),
                    messages.text("screens.stats.timing.avg", value=format_duration(row.avg_ms)),
                    messages.text("screens.stats.timing.max", value=format_duration(row.max_ms)),
                )
            )
            pairs.append((f"{_field('node')}{LABEL_SEP}{row.node_id}", timings))
    elif view.steps_by_node:
        pairs.append((_field("steps_by_node"), str(view.steps_by_node)))

    get_display().begin_screen()
    console.print(section_rule(messages.text("screens.title.stats")))
    console.print(key_value_lines(pairs, key_style="muted", val_style="body"))
    console.print(section_rule())
    get_display().end_screen()


def _print_raw_tool_names_note(console) -> None:
    """D6：这两屏按注册名显示工具，屏上说一句。

    只有 `/messages` 与 `/tools` 需要它——其余表面（transcript 块、审批标题、
    回放条目）走 `display_tool_name` 的 curated 名。原始名留着是因为它就是
    工具的身份：MCP 配置、模型看到的名字、审计记录里的名字都是它，curated
    表只是终端显示层的转换（见 layout/naming.py）。
    """
    console.print(Text(messages.text("screens.listing.raw_tool_names"), style="muted"))


def _field(name: str) -> str:
    """key_value 列表的标签列。字段名与目录键同形，一个字段一条。"""
    return messages.text(f"screens.field.{name}")


def _format_context_estimate(view: StatsView) -> str:
    # latest= 是 usage 锚定校准后的口径(与 compact_at= 同单位);有锚时附
    # calibration= 系数,读者可据此换回本地原始估算。字段名按 D10 留渲染层。
    value = f"latest={view.context_tokens:,}  compact_at={view.compact_at_tokens:,}"
    if view.calibration_ratio is not None:
        value += f"  calibration={view.calibration_ratio:.2f}x"
    return value


def _format_last_prompt_tokens(view: StatsView) -> str:
    # local_estimate= 是与 provider 数值同一 llm step 的本地原始估算——校准
    # ratio 的分母,刻意不叫 context_estimate:下一行同名字段的 latest= 是校准
    # 后的口径,二者有锚时必然不相等。按 D10 内联字段名留在渲染层。
    if view.last_reported_prompt_tokens is None:
        return "-"
    reported = f"{view.last_reported_prompt_tokens:,}"
    if view.last_prompt_estimated_tokens is None:
        return reported
    return f"{reported}  local_estimate={view.last_prompt_estimated_tokens:,}"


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
