"""Static screens for v2 REPL: banner, help, slash command views."""

from __future__ import annotations

from datetime import datetime

from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, Group, RenderableType, RenderResult
from rich.padding import Padding
from rich.segment import Segment
from rich.text import Text

from austere.app.views import (
    MessagesView,
    ReplayApprovedPlan,
    ReplayEvent,
    ReplayEviction,
    ReplayMessage,
    ReplaySummary,
    ReplayToolResult,
    ReplayUserPrompt,
    ReplayView,
    RunsView,
    StatsView,
    SummaryView,
    ToolsView,
    WakeNoticeView,
    WakeTaskRow,
)
from austere.tui.console import OUTPUT_MARGIN_COLUMNS, OutputMargin, get_console, without_output_margin
from austere.tui.layout import branch_ruled, display_tool_name, key_value_lines, left_ruled, section_rule
from austere.tui.markdown import CompactMarkdown
from austere.tui.markdown_wrap import CJKText
from austere.tui.theme import GLYPHS
from austere.tui.tool_renderers import ToolRenderContext, get_renderer


def print_banner(
    provider: str,
    model: str,
    *,
    mcp: bool = False,
    reasoning: str = "default",
) -> None:
    console = get_console()

    title = Text("austere", style="banner.title")

    meta = Text()
    meta.append(model, style="banner.meta")
    meta.append(f" {GLYPHS['label_sep']} ", style="muted")
    meta.append(reasoning, style="banner.meta")
    if mcp:
        meta.append(f" {GLYPHS['label_sep']} ", style="muted")
        meta.append("mcp", style="muted")

    hint = Text(
        f"/help for commands {GLYPHS['label_sep']} /exit to quit "
        f"{GLYPHS['label_sep']} shift+tab approval {GLYPHS['label_sep']} ctrl+l clears input "
        f"{GLYPHS['label_sep']} ctrl+j newline {GLYPHS['label_sep']} esc/ctrl+c stop {GLYPHS['label_sep']} esc retract",
        style="muted",
    )

    with without_output_margin(console):
        console.print()
        console.print(left_ruled(Group(title, meta), rule_style="left_rule.accent"))
        console.print()
        console.print(hint)
        console.print()


def print_help() -> None:
    console = get_console()
    rows = [
        ("/exit, /quit", "exit the repl"),
        ("/messages", "print history items"),
        ("/attach <path>", "attach an image to the next prompt"),
        ("Alt+V / Ctrl+V", "paste the system clipboard (use Alt+V in Windows Terminal)"),
        ("/clear", "clear conversation"),
        ("/stats", "run / step / token stats"),
        ("/compact", "compact context in tiers ('/compact force' always summarizes)"),
        ("/summary", "print latest summary"),
        ("@planner <task>, /plan <task>", "enter plan mode (persists across turns); bare /plan exits"),
        ("/tools", "list available tools"),
        ("/skill [list | reload | <name> [task]]", "list / reload skills, or load one"),
        ("/save", "save current run snapshot"),
        ("/runs", "list saved run snapshots"),
        ("/checkpoints", "list conversation rollback points"),
        ("/rollback [id|--last-turn], Esc Esc", "choose a rollback point and scope"),
        ("/resume [id|latest]", "load a run; continue if executable"),
        ("/delete-run <id>", "delete a saved run snapshot"),
        ("/prune-runs --done", "delete completed run snapshots"),
        ("/approval", "cycle approval mode: manual / auto edits / auto (shift+tab)"),
    ]
    console.print()
    console.print(section_rule("commands"))
    console.print(key_value_lines(rows, key_style="accent", val_style="muted"))
    console.print(section_rule())
    console.print()


def print_messages(view: MessagesView) -> None:
    console = get_console()
    console.print()
    console.print(section_rule(f"history · {len(view.items)} items"))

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


def print_run_replay(view: ReplayView) -> None:
    if view.event_backed:
        _print_event_replay(view)
        return
    _print_memory_replay(view)


def _print_event_replay(view: ReplayView) -> None:
    from austere.tui.display import get_display
    from austere.tui.events import (
        commit_pending_tool_blocks,
        flush_event_stream_v2,
        on_event_v2,
        reset_event_stream_v2,
    )

    reset_event_stream_v2()

    for entry in view.entries:
        if not isinstance(entry, ReplayEvent):
            # 这些块直接打印、不过事件流,而事件流可能正攥着一个未封口的块
            # (held call / spawn 折叠 / 读批次)。先封口,否则它会落到这条
            # 直接打印的下面——跨 turn 时就是落到下一轮的用户提示下面。
            commit_pending_tool_blocks()
        if isinstance(entry, ReplayUserPrompt):
            get_display().hide()
            _print_replayed_user_prompt(entry.text)
        elif isinstance(entry, ReplayApprovedPlan):
            get_display().hide()
            _print_replayed_approved_plan(entry.text)
        elif isinstance(entry, ReplayEvent):
            on_event_v2(entry.event)
        elif isinstance(entry, ReplaySummary):
            get_display().hide()
            _print_replayed_summary(entry.text)
        elif isinstance(entry, ReplayEviction):
            get_display().hide()
            _print_replayed_eviction(entry.text)

    flush_event_stream_v2()
    get_display().hide()


class _UserMessageLine:
    """Render one source line as CJK-aware, full-width highlighted rows."""

    def __init__(self, text: CJKText) -> None:
        self.text = text

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        style = console.get_style("user_message")
        lines = console.render_lines(self.text, options, pad=False)
        for line in lines:
            cell_width = sum(segment.cell_length for segment in line)
            yield from line
            if cell_width < options.max_width:
                yield Segment(" " * (options.max_width - cell_width), style)
            yield Segment.line()


def print_user_message(text: str, *, label: str = "", trailing_blank: bool = False) -> None:
    """Echo a user message into the transcript with the full-width highlight.

    Shared by the live prompt echo (adapter) and resume/replay so both render
    identically — a background-highlighted block, never rule-wrapped.
    """
    console = get_console()
    with without_output_margin(console):
        for index, line_text in enumerate(text.split("\n")):
            line = CJKText(style="user_message")
            if index == 0:
                line.append(f"{GLYPHS['prompt_prefix']} ", style="prompt")
                if label:
                    line.append(f"{label} ", style="muted")
            else:
                line.append("  ")
                if label:
                    line.append(" " * (len(label) + 1))
            line.append(line_text, style="user_input")
            console.print(_UserMessageLine(line))
        if trailing_blank:
            console.print()
        else:
            # Direct print outside the display protocols: mark the blank-less
            # end so the live region supplies its leading gap.
            from austere.tui.display import get_display

            get_display().note_transcript_text()


def _print_replayed_user_prompt(content: str) -> None:
    # Match the live echo: a background-highlighted block (no rule wrapper), with
    # a blank line above and below for separation from surrounding replay output.
    get_console().print()
    print_user_message(content, trailing_blank=True)


def _print_replayed_approved_plan(plan_text: str) -> None:
    console = get_console()
    console.print()
    console.print(section_rule("approved plan"))
    console.print(Padding(CompactMarkdown(plan_text or "(empty plan)"), (0, 0, 1, 2)))
    console.print(section_rule())
    console.print()


def _print_replayed_summary(summary_text: str) -> None:
    console = get_console()
    console.print(Text("summary", style="warning"))
    console.print(Padding(CompactMarkdown(summary_text), (0, 0, 1, 2)))


def _print_replayed_eviction(text: str) -> None:
    console = get_console()
    console.print(Padding(Text(text, style="muted"), (0, 0, 1, 0)))


def _print_memory_replay(view: ReplayView) -> None:
    console = get_console()
    if not view.entries:
        return
    console.print()
    console.print(section_rule("replay"))
    for entry in view.entries:
        if isinstance(entry, ReplayMessage):
            if entry.role == "user" and entry.text:
                _print_replayed_user_prompt(entry.text)
            elif entry.role == "assistant":
                if entry.text or entry.tool_names:
                    console.print(Text("assistant", style="body"))
                if entry.text:
                    console.print(Padding(CompactMarkdown(entry.text), (0, 0, 1, 2)))
                if entry.tool_names:
                    console.print(
                        Padding(
                            Text(
                                f"tool calls: {', '.join(display_tool_name(n) for n in entry.tool_names)}",
                                style="muted",
                            ),
                            (0, 0, 1, 2),
                        )
                    )
        elif isinstance(entry, ReplayApprovedPlan):
            _print_replayed_approved_plan(entry.text)
        elif isinstance(entry, ReplayToolResult):
            status_line = _replay_tool_status_line(entry)
            if status_line:
                console.print(Padding(status_line, (0, 0, 0, 2)))
            renderer = get_renderer(entry.tool_name)
            result = renderer.render_result(
                ToolRenderContext(
                    name=entry.tool_name,
                    arguments=entry.arguments,
                    display_arguments=entry.display_arguments,
                    status=entry.status,
                    result_text=entry.text,
                    display_diff=entry.display_diff,
                    display_metadata=entry.display_metadata,
                )
            )
            if result is not None:
                console.print(Padding(result, (0, 0, 1, 2)))
        elif isinstance(entry, ReplaySummary):
            _print_replayed_summary(entry.text)
        elif isinstance(entry, ReplayEviction):
            _print_replayed_eviction(entry.text)
    console.print(section_rule())
    console.print()


def _replay_tool_status_line(entry: ReplayToolResult) -> Text | None:
    if not (entry.status_detail or entry.provider or entry.risk):
        return None
    meta: list[str] = []
    status = entry.status_detail or entry.status
    # Success stays silent of the status word (Unix philosophy): the journal
    # marks a successful call "completed" and the result "ok" — hide both, and
    # surface only a genuine problem (error/failed/denied/canceled/
    # unknown_after_crash). provider/risk meta still print when present.
    if status and status not in ("ok", "completed"):
        meta.append(status)
    if entry.provider:
        meta.append(f"provider={entry.provider}")
    if entry.risk:
        meta.append(f"risk={entry.risk}")
    if not meta:
        return None
    # Mirror the live tool-line grammar so replay matches: the tool name carries
    # the slate-blue `label.tool` hue, separators and metadata stay muted.
    sep = f" {GLYPHS['label_sep']} "
    line = Text()
    line.append(display_tool_name(entry.tool_name), style="label.tool")
    for item in meta:
        line.append(sep, style="muted")
        line.append(item, style="muted")
    return line


def print_summary(view: SummaryView) -> None:
    console = get_console()
    if not view.has_summary:
        console.print(Text("no summary yet.", style="muted"))
        console.print()
        return
    console.print()
    console.print(section_rule(f"summary · id={view.summary_id}"))
    console.print(CompactMarkdown(view.text))
    console.print(section_rule())
    console.print()


def print_tools(view: ToolsView) -> None:
    console = get_console()
    console.print()
    console.print(section_rule(f"tools · {len(view.tools)}"))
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
    console.print(section_rule(f"runs · {len(view.runs)}"))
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
                    f"node · {row.node_id}",
                    f"{row.count}× · total {_format_duration_ms(row.total_ms)}"
                    f" · avg {_format_duration_ms(row.avg_ms)} · max {_format_duration_ms(row.max_ms)}",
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


def print_error(message: str) -> None:
    console = get_console()
    line = Text()
    line.append("error  ", style="danger")
    line.append(message, style="body")
    with without_output_margin(console):
        console.print(line)


def print_info(message: str) -> None:
    console = get_console()
    with without_output_margin(console):
        console.print(Text(message, style="muted"))


_WAKE_COMMAND_LIMIT = 48
_WAKE_COMMAND_MIN = 8


def print_wake_notice(view: WakeNoticeView) -> None:
    """Background-task completion notice: a ● bullet colored by exit status.

    One task is one line. Several tasks become a neutral head line with one
    ⎿ row per task, each row carrying its own exit colour.

    Rendered by the BACKGROUND_TASK_NOTIFIED event handler (live and replay
    alike); the leading gap comes from the handler's transcript-gap flush.
    Always ends on a blank line so the following block never glues onto it.
    """
    console = get_console()
    if not view.tasks:
        print_info("background task finished")
        console.print()
        return

    if len(view.tasks) == 1:
        task = view.tasks[0]
        body: RenderableType = _WakeLine(task, prefix="Background task")
        marker_style = _wake_style(task.exit_code)
    else:
        rows = [
            branch_ruled(_WakeLine(task, prefix="task"), glyph_style=_wake_style(task.exit_code)) for task in view.tasks
        ]
        head = Text(f"{len(view.tasks)} background tasks finished", style="muted", no_wrap=True, overflow="ellipsis")
        body = Group(head, *rows)
        marker_style = "tool"

    with without_output_margin(console):
        console.print(
            OutputMargin(
                body,
                OUTPUT_MARGIN_COLUMNS,
                marker=GLYPHS["response_prefix"],
                marker_style=marker_style,
            )
        )
    console.print()


class _WakeLine:
    """One task's status line, always exactly one row.

    The task's label — the call's explanation, or its command when none was
    recorded — is the only elastic part: it shrinks to whatever the terminal
    leaves after the task id and the exit status, and is dropped entirely
    before the status is touched. Task id and status are fixed, so below
    roughly 52 columns the row still ends in the line-level ellipsis and the
    status is cropped with it — the ● colour stays the width-proof signal.
    """

    def __init__(self, task: WakeTaskRow, *, prefix: str) -> None:
        self.task = task
        self.prefix = prefix

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        sep = f" {GLYPHS['label_sep']} "
        head = f"{self.prefix} '{self.task.task_id}'"
        status = _wake_status_text(self.task.exit_code)
        budget = options.max_width - cell_len(head) - cell_len(status) - 2 * cell_len(sep)

        line = Text(no_wrap=True, overflow="ellipsis")
        line.append(head, style="muted")
        # Same identity as the kill bubble and the panel row: why the task was
        # started outlives the call block that showed the command.
        command = _fit_command(self.task.explanation or self.task.command, budget)
        if command:
            line.append(sep, style="muted")
            line.append(command, style="muted")
        line.append(sep, style="muted")
        line.append(status, style=_wake_style(self.task.exit_code))
        yield line


def _fit_command(command: str, budget: int) -> str:
    text = " ".join((command or "").split())
    limit = min(_WAKE_COMMAND_LIMIT, budget)
    if not text or limit < _WAKE_COMMAND_MIN:
        return ""
    if cell_len(text) <= limit:
        return text
    kept = ""
    for char in text:
        if cell_len(kept) + cell_len(char) > limit - 1:
            break
        kept += char
    return f"{kept}…"


def _wake_status_text(exit_code: int) -> str:
    # POSIX subprocess convention: a negative return code is -signal. Windows
    # exit codes are never negative, so this stays a POSIX-only reading.
    if exit_code < 0:
        return f"killed by signal {abs(exit_code)}"
    return f"exit {exit_code}"


def _wake_style(exit_code: int) -> str:
    return "success" if exit_code == 0 else "danger"


def print_blank() -> None:
    get_console().print()


def print_group(*renderables) -> None:
    get_console().print(Group(*renderables))


def _format_time(ts: float) -> str:
    if ts <= 0:
        return "-"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
