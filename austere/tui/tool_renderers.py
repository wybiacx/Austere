"""Tool renderer registry — the core extension point for v2 TUI.

加新工具或自定义现有工具渲染：写一个 `ToolRenderer` 子类并 `register()`，
不需要改 events.py。
"""

from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass, field
from pathlib import PurePath
from typing import Any
from urllib.parse import urlparse

from rich.console import Console, ConsoleOptions, Group, RenderableType, RenderResult
from rich.padding import Padding
from rich.segment import Segment
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from austere.app.views import SubagentNoticeTask
from austere.core.tools.implementations.plan_mode import PLAN_URI_PREFIX
from austere.core.tools.implementations.subagent import (
    SUBAGENT_TOOL_CALL_MARKER,
    TASK_BRIEF_LIMIT,
)
from austere.core.tools.implementations.tasks import TASK_TOOL_NAMES
from austere.tui.layout import (
    READ_BATCH_RECENT_OPS,
    branch_ruled,
    display_tool_name,
    format_elapsed,
    info_line,
    key_value_lines,
    left_ruled,
    status_line,
)
from austere.tui.markdown import CompactMarkdown
from austere.tui.theme import GLYPHS, PALETTE

_RESULT_PREVIEW_LINES = 12
# Execution (bash/shell) merged-block output preview. Kept short so a long run's
# transcript stays scannable; the shared _RESULT_PREVIEW_LINES governs other
# tools' previews and is deliberately left untouched.
_EXEC_RESULT_PREVIEW_LINES = 4
# Exploration subagent merged-block conclusion preview, matched to the live
# progress box's budget so the block keeps the same footprint before and after
# it lands. A delegation's whole point is that its raw material never enters the
# transcript; the conclusion is a summary already, and the full text stays in
# the tool journal and the model's context.
_EXPLORE_RESULT_PREVIEW_LINES = 5
# write_file result-block transcript caps. A write_file result is whole-file
# material (a full rewrite's diff or a new file's entire content), so it gets a
# capped preview — the full change lives in the approval panel (manual /
# DANGEROUS-escalated calls), the tool journal, and the file on disk. Diff rows
# (context and gap rows included) get more room than a new file's full content,
# which is model-authored text with low information density. update_file is
# deliberately uncapped: its edits are small and targeted, and the diff is the
# user's view of the change.
_WRITE_RESULT_DIFF_LINES = 20
_WRITE_RESULT_CONTENT_LINES = 10
_EXIT_CODE_RE = re.compile(r"^\[exit code: (-?\d+)\]\s*$")
_DIFF_TOKEN_RE = re.compile(r"\w+|\s+|[^\w\s]+", re.UNICODE)


@dataclass
class ToolRenderContext:
    """传给每个渲染钩子的统一上下文。"""

    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    display_arguments: dict[str, Any] = field(default_factory=dict)
    status: str = ""
    result_text: str = ""
    # 审批阶段的只读预览（带真实行号 diff），由 ToolInvocation.preview 透传；
    # 仅审批渲染用（render_approval_detail），结果/replay 渲染不用它。可能为 None。
    preview: Any = None
    # 审批阶段 first-party bash/shell 的实际 OS sandbox 状态；其他工具为 None。
    execution_sandboxed: bool | None = None
    # 结果阶段展示 diff：来自 completed 事件 payload 的 display_diff（源自
    # result.display_diff，已持久化），供 live 与 replay 渲染写后 diff。
    display_diff: str = ""
    # 工具特定的 UI 展示载荷（源自 result.display_metadata，已持久化、不进 LLM
    # 投影）：exit_plan_mode 的获批计划正文（"plan_document"）走这里。
    display_metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> ToolRenderContext:
        args = payload.get("arguments", {})
        if not isinstance(args, dict):
            args = {}
        display_args = payload.get("display_arguments", {})
        if not isinstance(display_args, dict):
            display_args = args
        display_metadata = payload.get("display_metadata", {})
        if not isinstance(display_metadata, dict):
            display_metadata = {}
        return cls(
            name=str(payload.get("name", "") or "tool"),
            arguments=args,
            display_arguments=display_args,
            status=str(payload.get("status", "") or ""),
            result_text=str(payload.get("text", "") or ""),
            display_diff=str(payload.get("display_diff", "") or ""),
            display_metadata=display_metadata,
        )

    @property
    def arguments_for_display(self) -> dict[str, Any]:
        return self.display_arguments or self.arguments


# ── base / generic renderer ──────────────────────────────────────────────────


class ToolRenderer:
    """所有 renderer 的基类。子类至少覆盖 `name`。"""

    name: str = "generic"
    quiet_result_on_ok: bool = False
    # Skip the call block (args preview) in the timeline. Used by tools whose
    # detail is surfaced elsewhere — e.g. task tools render to the pinned task
    # panel — but still want a one-line completion marker.
    suppress_call: bool = False
    # The completion result re-renders everything the call block carried
    # (head, target, detail), so a call block still held at completion is
    # dropped instead of flushed — one merged block, not two near-identical
    # neighbors. Write tools and merged execution tools set this.
    result_supersedes_call: bool = False
    # Long-running tool whose call block is held through the whole run: its
    # identifier line (live_context_line) lives in the live toolbar while
    # running and the completion prints one merged block (head · exit +
    # identifier + output preview). Implies result_supersedes_call. A renderer
    # that sets this MUST supply `render_merged_result` and `execution_ok` —
    # the completion handler calls both (RunBashRenderer for bash/shell,
    # ExploreRenderer for the exploration subagent).
    merged_execution: bool = False
    # The live streamed-output window is a running-time surface only: at
    # completion it is dropped and the renderer's own result block is
    # committed. Set by tools whose result carries context the raw stream does
    # not (the background companions' task id and status line).
    streamed_output_is_live_only: bool = False
    # Whether the approval detail body gets the left-rule wrap. Shell commands
    # opt out: a bare highlighted command reads better than a ruled block.
    approval_detail_ruled: bool = True

    def is_merged_execution(self, ctx: ToolRenderContext) -> bool:
        """Per-call merged-execution decision; defaults to the class flag.

        Explore splits on run_in_background: a background spawn returns
        immediately (normal call/result pair), only the sync path holds its
        block for the single merged completion.
        """
        return self.merged_execution

    def label(self, ctx: ToolRenderContext) -> str:
        return display_tool_name(ctx.name)

    # Visual-line budget for that identifier line, shared by the live box and
    # the committed block (they must not reflow against each other). Two lines
    # for a command — its tail carries flags that change what ran. One is enough
    # for prose the model wrote for itself (the subagent task): the full text
    # lives in the approval panel and the tool journal.
    live_context_max_lines: int = 2
    # Tail budget for the live output box while the call streams, or None for
    # the shared default. A tool whose progress lines are long and low-density
    # (the subagent's `→ tool(args)` trail) takes a shorter one so the box does
    # not dominate the space above the input.
    live_output_max_lines: int | None = None
    # Prefix marking one tool call in this tool's live output, or None when its
    # stream has nothing countable. The live box tallies matching lines into its
    # head (`N tools`) — renderer-owned like the rest of the box's content, so
    # another tool's stdout happening to contain the same glyph is never counted.
    live_tool_call_marker: str | None = None

    def live_context_line(self, ctx: ToolRenderContext) -> str:
        """Identifier line for the live output box while the call runs.

        Says WHAT is running when the tool name alone does not: the command for
        execution tools, the task id for the background companions, the task for
        the exploration subagent. Empty means the live box keeps its bare
        `<tool> · output` head. The committed block renders the same string, so
        overriding this and the block's identifier line together keeps the
        live→committed handoff free of reflow.
        """
        args = ctx.arguments
        return str(args.get("command", "") or args.get("task_id", "") or "")

    def live_head_suffix(self, ctx: ToolRenderContext) -> str:
        """Extra context for the live box's HEAD line, or empty for a bare name.

        Says WHY the call is running where the identifier line only says what:
        bash surfaces the model's `explanation`. The committed block's head
        already carries it, so this keeps the live face from being the only
        place the reason is missing. Renderer-owned for the same reason
        `live_context_line` is — the raw output stream does not carry it.
        """
        return ""

    def render_call(self, ctx: ToolRenderContext) -> RenderableType:
        head = Text()
        head.append(self.label(ctx), style="label.tool")

        body = self._format_args(ctx.arguments_for_display)
        return Group(head, Text(""), left_ruled(body, rule_style="left_rule.tool"))

    def render_result(self, ctx: ToolRenderContext) -> RenderableType | None:
        ok = ctx.status == "ok" or ctx.status == ""
        if self.quiet_result_on_ok and ok:
            return None

        exit_code, body_text = _strip_exit_code(ctx.result_text)
        if not ok:
            return _result_block(ctx.name, ctx.status, body_text, kind="error")

        extra = f"exit {exit_code}" if exit_code is not None else ""
        return _result_block(
            ctx.name,
            "ok",
            body_text,
            extra=extra,
            kind="ok",
        )

    def result_bullet_style(self, ctx: ToolRenderContext) -> str | None:
        """Style name for a far-left ● bullet on the result head, or None for no
        bullet. Tools whose result reads as produced output (web_search/fetch)
        opt in with "success"/"danger" so the transcript matches the bash block.
        """
        return None

    def render_denied(self, ctx: ToolRenderContext) -> RenderableType | None:
        """Custom rendering for a denied/canceled call, or None to keep the
        generic one-line ``<name> · denied · <reason>``. Opting in gets a red ●
        head plus the reason under a ⎿ branch (the events layer supplies the
        bullet)."""
        return None

    def render_approval_detail(self, ctx: ToolRenderContext) -> RenderableType:
        if not ctx.arguments:
            return Text("(no arguments)", style="muted")
        args = ctx.arguments_for_display
        pairs = [(key, _preview_value(args[key])) for key in args]
        return key_value_lines(pairs, key_style="approval.key", val_style="approval.value")

    def approval_title_suffix(self, ctx: ToolRenderContext) -> str:
        return ""

    def render_approval_title(self, ctx: ToolRenderContext) -> RenderableType | None:
        """Custom approval-panel title renderable (may span lines), or None to
        use the generic `<ToolName> · <approval_title_suffix>` head."""
        return None

    def approval_title_bullet_style(self, ctx: ToolRenderContext) -> str | None:
        """Style for a far-left approval-title bullet, or None for a plain margin."""
        return None

    # helpers

    def _format_args(self, arguments: dict[str, Any]) -> RenderableType:
        if not arguments:
            return Text("(no arguments)", style="muted")
        pairs = [(key, _preview_value(arguments[key])) for key in arguments]
        return key_value_lines(pairs)


# ── filesystem ───────────────────────────────────────────────────────────────


class ReadFileRenderer(ToolRenderer):
    name = "read_file"
    quiet_result_on_ok = True

    def render_call(self, ctx):
        path = str(ctx.arguments_for_display.get("file_path", "."))
        return _tool_head(self.name, path)


class FindFilesRenderer(ToolRenderer):
    name = "find_files"
    quiet_result_on_ok = True

    def render_call(self, ctx):
        args = ctx.arguments_for_display
        path = str(args.get("path", "."))
        include = str(args.get("include", "*"))
        if include != "*":
            path = f"{path} ({include})"
        return _tool_head(self.name, path)


class ListDirectoryRenderer(ToolRenderer):
    name = "list_directory"
    quiet_result_on_ok = True

    def render_call(self, ctx):
        args = ctx.arguments_for_display
        path = str(args.get("path", "."))
        depth = args.get("depth", 1)
        if depth != 1:
            path = f"{path} (depth {depth})"
        return _tool_head(self.name, path)


class GrepRenderer(ToolRenderer):
    name = "grep"
    quiet_result_on_ok = True
    # rg/grep 是装配期二选一的同用途工具,统一显示成 "Search"(见 _TOOL_DISPLAY_NAMES),
    # transcript 不再随机器上有没有 ripgrep 而变。

    def _format_args(self, arguments):
        pairs = [
            ("pattern", _preview_value(arguments.get("pattern", ""))),
            ("path", str(arguments.get("path", "."))),
        ]
        return key_value_lines(pairs)


class RgRenderer(GrepRenderer):
    name = "rg"


class FileInfoRenderer(ToolRenderer):
    name = "file_info"
    quiet_result_on_ok = True

    def render_call(self, ctx):
        return _tool_head(self.name, str(ctx.arguments_for_display.get("file_path", ".")))


class WriteFileRenderer(ToolRenderer):
    name = "write_file"
    result_supersedes_call = True

    def render_call(self, ctx):
        path = str(ctx.arguments_for_display.get("file_path", "?"))
        return _tool_head(self.name, path)

    def render_approval_detail(self, ctx):
        path = str(ctx.arguments_for_display.get("file_path", "?"))
        content = ctx.arguments.get("content")
        if not isinstance(content, str):
            return Text("missing argument: content", style="danger")

        preview = ctx.preview
        # Overwriting an existing file: show a line-numbered diff against the
        # current contents so the reviewer can catch an accidental clobber.
        if preview is not None and getattr(preview, "tool", "") == "write_file":
            if preview.kind == "error":
                return Text(preview.error or "preview unavailable", style="danger")
            if preview.kind == "overwrite":
                header = Text("overwrite existing file", style="muted")
                if not preview.diff:
                    note = preview.error or "(no textual diff)"
                    return Group(header, Text(""), Text(note, style="muted"))
                return Group(header, Text(""), _render_review_diff(preview.diff, lang=_guess_lang(path)))
            # kind == "create": fall through to the new-content preview below.

        header = Text("new file", style="muted")
        return Group(header, Text(""), _capped_code(content, _guess_lang(path)))

    def approval_title_suffix(self, ctx):
        return str(ctx.arguments_for_display.get("file_path", "") or "")

    def render_result(self, ctx):
        path = str(ctx.arguments_for_display.get("file_path", "?"))
        if ctx.status != "ok":
            # Carry the path on failure too: an auto-approved write drops its call
            # block, so this error head is the only place the target file appears.
            return _result_block("write_file", ctx.status, ctx.result_text, extra=path, kind="error")
        head = info_line("write_file", extra=path)
        # Overwriting an existing file: the completed event carries the execution
        # -time diff (result.display_diff), so show the compact diff instead of
        # the whole new file. A new file has no "before" (empty display_diff), so
        # it falls through to the content preview below.
        if ctx.display_diff:
            return Group(
                head,
                Text(""),
                left_ruled(
                    _render_review_diff(ctx.display_diff, cap=_WRITE_RESULT_DIFF_LINES, lang=_guess_lang(path)),
                    rule_style="left_rule.tool",
                ),
            )
        content = ctx.arguments.get("content")
        if not isinstance(content, str) or not content.strip():
            return head
        # This is the unreviewed path (auto-approved writes; also replay): a
        # capped preview keeps the transcript scannable — the full content is in
        # the journal and the file itself. After a human approval, events
        # suppression prints only the status line.
        return Group(
            head,
            Text(""),
            left_ruled(
                _capped_code(content, _guess_lang(path), cap=_WRITE_RESULT_CONTENT_LINES),
                rule_style="left_rule.tool",
            ),
        )


class UpdateFileRenderer(ToolRenderer):
    name = "update_file"
    result_supersedes_call = True

    def render_call(self, ctx):
        path = str(ctx.arguments_for_display.get("file_path", "?"))
        return _tool_head(self.name, path)

    def render_approval_detail(self, ctx):
        path = str(ctx.arguments_for_display.get("file_path", "?"))
        old_string = ctx.arguments.get("old_string")
        if not isinstance(old_string, str) or not old_string:
            return Text("missing argument: old_string", style="danger")

        preview = ctx.preview
        if preview is not None and getattr(preview, "tool", "") == "update_file":
            if preview.kind == "error":
                return Text(f"will not apply: {preview.error}", style="danger")
            header = Text()
            count = preview.match_count
            if count > 1:
                header.append(f"{count} occurrences", style="warning")
            else:
                header.append("1 occurrence", style="muted")
            preview_path = str(getattr(preview, "path", "") or path)
            return Group(header, Text(""), _render_review_diff(preview.diff, lang=_guess_lang(preview_path)))

        header = Text("diff (no file context)", style="muted")
        new_string = ctx.arguments.get("new_string", "")
        if not isinstance(new_string, str):
            new_string = ""
        diff = f"--- {path} (before)\n+++ {path} (after)\n@@ -1,1 +1,1 @@\n-{old_string}\n+{new_string}"
        return Group(header, Text(""), _render_review_diff(diff, lang=_guess_lang(path)))

    def approval_title_suffix(self, ctx):
        return str(ctx.arguments_for_display.get("file_path", "") or "")

    def render_result(self, ctx):
        path = str(ctx.arguments_for_display.get("file_path", "?"))
        if ctx.status != "ok":
            # Carry the path on failure too: an auto-approved update drops its call
            # block, so this error head is the only place the target file appears.
            return _result_block("update_file", ctx.status, ctx.result_text, extra=path, kind="error")
        # The result text is diff-less now; the execution-time diff rides the
        # completed event as result.display_diff, so live and replay both show
        # it — in full: update_file edits are small and targeted, unlike
        # write_file's whole-file material. After a human approval the result
        # detail is suppressed to a status line (the approval panel already
        # showed the diff).
        head = info_line("update_file", extra=path)
        if not ctx.display_diff:
            return head
        return Group(
            head,
            Text(""),
            left_ruled(_render_review_diff(ctx.display_diff, lang=_guess_lang(path)), rule_style="left_rule.tool"),
        )


# ── execution ────────────────────────────────────────────────────────────────


class _ClampedCommand:
    """Plain-text command body wrapped and clamped to at most `max_lines`
    visual lines; an over-long command is cropped with a trailing …. The live
    toolbar renders the running command through this same primitive at the same
    width (`adapter._clamped_command_lines`), so the live→committed handoff
    never reflows.

    Embedded newlines and whitespace runs collapse to single spaces *before*
    wrapping, so a multi-line command flows as one logical line and the two-line
    clamp never silently drops a trailing line (e.g. a script's closing `done`).
    The full multi-line form stays visible in the approval panel and the tool
    journal; this transcript body is a compact summary."""

    def __init__(self, command: str, *, max_lines: int = 2) -> None:
        self.command = " ".join(command.split())
        self.max_lines = max_lines

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        lines = console.render_lines(Text(self.command), options, pad=False)
        if len(lines) <= self.max_lines:
            for line in lines:
                yield from line
                yield Segment.line()
            return
        for line in lines[: self.max_lines - 1]:
            yield from line
            yield Segment.line()
        # Crop the last kept line to leave a cell for the … truncation marker.
        last = Segment.adjust_line_length(lines[self.max_lines - 1], max(1, options.max_width - 1), pad=False)
        yield from last
        # Plain … (no style lookup): the command line is default-colored, and a
        # bare Console without the theme can't resolve a named style.
        yield Segment("…")
        yield Segment.line()


class _ClampedOutput:
    """Command output clamped to `max_lines`, counted after wrapping so a
    single 1000-char line can't blow the block open.

    Direction follows what the output is worth reading for. A successful
    command leads with its subject (`ls`, `git log`, `cat`), so the default
    keeps the HEAD and folds the rest into a footer below. A FAILING command
    is read for its diagnosis, and the execution tools put that at the end —
    `_format_output` appends stderr after stdout, so a traceback is structurally
    the last thing in the text. `tail=True` keeps those last lines instead and
    moves the notice above them, so a red block always carries its reason.

    Either way the omitted remainder stays in the tool journal and in the
    model's context, which always receive the full text.

    Lines are rendered one at a time and the walk stops at the budget, so a
    10k-line output never renders 10k lines to show 4. A line the budget cuts
    mid-way is cropped with a … (same idiom as `_ClampedCommand`) and counts as
    shown, so the notice only tallies lines with nothing on screen.
    """

    def __init__(self, text: str, *, max_lines: int, style: str = "body", tail: bool = False) -> None:
        self.lines = (text or "").splitlines()
        self.max_lines = max_lines
        self.style = style
        self.tail = tail

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        # The marker carries the body's own style: in a failed command's block
        # the text is `danger`, and a default-colored … would read as unrelated.
        # `default` keeps a themeless Console (an embedder's, a bare test one)
        # from raising MissingStyle — the same fallback `Text.render` uses.
        ellipsis = Segment("…", console.get_style(self.style, default=""))
        crop_width = max(1, options.max_width - 1)

        shown: list[list[Segment]] = []
        consumed = 0
        # Walking from the tail is the same budget loop in reverse: step back
        # through the lines and prepend, so the kept window grows upward.
        for line in reversed(self.lines) if self.tail else self.lines:
            remaining = self.max_lines - len(shown)
            if remaining <= 0:
                break
            wrapped = console.render_lines(Text(line, style=self.style), options, pad=False)
            consumed += 1
            if len(wrapped) > remaining:
                # Crop the line the budget cuts through, freeing a cell for the
                # marker on the side the drop happened — the START when walking
                # back, the END otherwise. Taking the cell from the other side
                # would delete a character the neighbouring line continues from,
                # so the two visible lines would no longer join up.
                if self.tail:
                    kept = wrapped[-remaining:]
                    _, rest = Segment.divide(kept[0], [1, options.max_width])
                    kept[0] = [ellipsis, *rest]
                else:
                    kept = wrapped[:remaining]
                    kept[-1] = [*Segment.adjust_line_length(kept[-1], crop_width, pad=False), ellipsis]
                shown = kept + shown if self.tail else shown + kept
                break
            shown = wrapped + shown if self.tail else shown + wrapped

        omitted = len(self.lines) - consumed
        # The notice is extra chrome outside the body, not one of the max_lines
        # the caller budgeted — the promised count still renders. It leads when
        # reading from the tail (what was dropped is above) and trails otherwise.
        notice: list[list[Segment]] = []
        if omitted > 0:
            label = f"… {omitted} earlier line(s) omitted" if self.tail else f"… {omitted} more line(s)"
            notice = console.render_lines(Text(label, style="muted"), options, pad=False)

        for segments in [*notice, *shown] if self.tail else [*shown, *notice]:
            yield from segments
            yield Segment.line()


class _ClampedMarkdown:
    """Model-authored markdown clamped to `max_lines` VISUAL lines.

    Source lines are the wrong unit here: one long paragraph is a single source
    line that wraps to dozens on a narrow terminal, so a source-line cap lets an
    unbounded block through — the same trap `_ClampedOutput` avoids for command
    output. Rendering before counting also removes any need to slice the markup:
    a cut inside a ``` fence would leave the parser swallowing the kept lines.

    Unlike `_ClampedOutput` this renders the whole document up front, because
    markdown has no per-line rendering. That is affordable exactly because the
    body is one LLM message (KB-scale), not a command's unbounded stdout.
    """

    def __init__(self, text: str, *, max_lines: int) -> None:
        self.text = text
        self.max_lines = max_lines

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        lines = console.render_lines(CompactMarkdown(self.text), options, pad=False)
        # Markdown blocks trail a blank line; counting it would spend budget on
        # nothing and report a phantom omitted line.
        while lines and not any(segment.text.strip() for segment in lines[-1]):
            lines.pop()
        omitted = len(lines) - self.max_lines
        for line in lines[: self.max_lines]:
            yield from line
            yield Segment.line()
        if omitted <= 0:
            return
        # Same footer wording as every other capped preview; the full text stays
        # in the tool journal and in the model's context.
        for line in console.render_lines(Text(f"… {omitted} more line(s)", style="muted"), options, pad=False):
            yield from line
            yield Segment.line()


class RunBashRenderer(ToolRenderer):
    name = "run_bash"
    approval_detail_ruled = False
    result_supersedes_call = True
    merged_execution = True
    syntax_lang = "bash"

    def render_call(self, ctx):
        return Group(
            self.execution_call_head(ctx),
            Padding(self.execution_command_body(ctx), (0, 0, 0, 2)),
        )

    def execution_call_head(self, ctx: ToolRenderContext) -> Text:
        head = Text()
        head.append(self.label(ctx), style="label.tool")
        suffix = self.approval_title_suffix(ctx)
        if suffix:
            head.append(f" {GLYPHS['label_sep']} ", style="muted")
            head.append(suffix, style="label.tool")
        timeout = ctx.arguments.get("timeout")
        if timeout is not None:
            head.append(f"  timeout={timeout}s", style="muted")
        return head

    def execution_command_body(self, ctx: ToolRenderContext) -> RenderableType:
        # Plain text, not syntax-highlighted: the executed command reads as one
        # string in the transcript and live tail (only the approval panel
        # highlights it). Long commands clamp to two lines with a trailing ….
        return _ClampedCommand(str(ctx.arguments.get("command", "")), max_lines=self.live_context_max_lines)

    def execution_ok(self, ctx: ToolRenderContext) -> bool:
        """Whether the call reads as a success: the tool ran AND the command
        exited 0.

        The single source of truth for everything the outcome drives — the head's
        status word, the ● bullet, the rule colour, and which end of the output
        the preview folds away. Callers that need only the verdict use this
        instead of building a head they throw away.
        """
        exit_code, _ = _strip_exit_code(ctx.result_text)
        return ctx.status == "ok" and (exit_code is None or exit_code == 0)

    def execution_result_head(
        self,
        ctx: ToolRenderContext,
        *,
        note: Text | None = None,
        duration_ms: int | None = None,
    ) -> tuple[Text, bool]:
        """Merged-block head: `Bash · <suffix>  timeout=Ns [· note] [· status] · exit N [· Nms]`.

        The status word only shows on failure (danger, never swallowed); a
        clean run stays silent of it like the rest of the transcript.
        """
        exit_code, _ = _strip_exit_code(ctx.result_text)
        ok = self.execution_ok(ctx)
        head = self.execution_call_head(ctx)
        sep = f" {GLYPHS['label_sep']} "
        if note is not None and note.plain:
            head.append(sep, style="muted")
            head.append_text(note)
        if not ok:
            status = ctx.status if ctx.status not in ("", "ok") else "error"
            head.append(sep, style="muted")
            head.append(status, style="danger")
        if exit_code is not None:
            head.append(sep, style="muted")
            head.append(f"exit {exit_code}", style="muted")
        if duration_ms is not None:
            head.append(sep, style="muted")
            head.append(f"{duration_ms}ms", style="muted")
        return head, ok

    def render_approval_detail(self, ctx):
        command = ctx.arguments.get("command")
        if not isinstance(command, str) or command == "":
            return Text("missing argument: command", style="danger")

        # 无左竖条的命令用与 markdown 围栏代码块同款的底色块提供边界感。
        return Syntax(
            command,
            self.syntax_lang,
            theme="ansi_dark",
            background_color=PALETTE["code_bg"],
            line_numbers=False,
            word_wrap=True,
            padding=(1, 0, 1, 1),
        )

    def live_head_suffix(self, ctx):
        # Same string the committed head appends, from the same builder: outside
        # the approval path `execution_sandboxed` is never populated, so what
        # reaches the live head is the explanation alone.
        return self.approval_title_suffix(ctx)

    def approval_title_suffix(self, ctx):
        parts: list[str] = []
        explanation = ctx.arguments.get("explanation")
        if isinstance(explanation, str) and explanation.strip():
            # Collapse newlines/whitespace so the single-line panel title stays clean.
            parts.append(" ".join(explanation.split()))
        if ctx.execution_sandboxed is not None:
            parts.append("in sandbox" if ctx.execution_sandboxed else "out of sandbox")
        return f" {GLYPHS['label_sep']} ".join(parts)

    def render_result(self, ctx):
        return self.render_merged_result(ctx)

    def render_merged_result(
        self,
        ctx: ToolRenderContext,
        *,
        note: Text | None = None,
        duration_ms: int | None = None,
    ) -> RenderableType:
        """One block for the whole call: head (with exit code) + command + output preview.

        The single completion path for execution tools — live (streamed or not)
        and replay alike. The call block never printed separately, so the
        command always renders here. A clean run with no output shows just head
        + command.

        The preview folds away from what matters: a successful run keeps its
        first lines, a failure keeps its last ones (see `_ClampedOutput`), so a
        red block always shows the diagnosis instead of a banner.
        """
        head, ok = self.execution_result_head(ctx, note=note, duration_ms=duration_ms)
        _, body_text = _strip_exit_code(ctx.result_text)
        glyph_style = "left_rule.tool" if ok else "left_rule.danger"
        rows: list[RenderableType] = [head, Padding(self.execution_command_body(ctx), (0, 0, 0, 2))]
        if any(line.strip() for line in (body_text or "").splitlines()):
            body = _ClampedOutput(
                body_text,
                max_lines=_EXEC_RESULT_PREVIEW_LINES,
                style="body" if ok else "danger",
                tail=not ok,
            )
            rows.append(Padding(branch_ruled(body, glyph_style=glyph_style), (0, 0, 0, 2)))
        return Group(*rows)


class BashAliasRenderer(RunBashRenderer):
    name = "bash"


class ShellRenderer(RunBashRenderer):
    name = "shell"
    syntax_lang = "powershell"


class _BackgroundTaskCompanionRenderer(ToolRenderer):
    """bash_output/bash_kill 及 shell 变体:一次调用一个块。

    call 块与结果块都以 task_id 开头,分开渲染纯属重复——call 块被 hold,
    完成时只落 `<Name> · <task_id>` 头 + 结果体的单块(result_supersedes_call);
    call 渲染只在降级 flush(denied/crash)时出现,保持一行紧凑。

    bash_output 带 wait 阻塞时会实时推 output delta,但那只是运行期的 live 面:
    完成时仍落本 renderer 的结果块,因为 task_id 与 status 行不在裸流里。
    """

    result_supersedes_call = True
    streamed_output_is_live_only = True

    def _task_id(self, ctx: ToolRenderContext) -> str:
        return str(ctx.arguments_for_display.get("task_id", "") or "")

    def result_bullet_style(self, ctx):
        # Far-left ● on the committed head: green on success, red on failure —
        # the same bash-block signal as the execution tools these companions
        # read output from / kill.
        return "success" if (ctx.status == "ok" or ctx.status == "") else "danger"

    def render_call(self, ctx):
        return _tool_head(self.name, self._task_id(ctx))

    def render_result(self, ctx):
        status = ctx.status if ctx.status not in ("", "ok") else "ok"
        kind = "ok" if status == "ok" else "error"
        # Keep it short like the execution tail, but from the HEAD: background
        # task output leads with a `status:` line that must stay visible.
        return _result_block(
            ctx.name,
            status,
            ctx.result_text,
            extra=self._task_id(ctx),
            kind=kind,
            branch=True,
            max_lines=_EXEC_RESULT_PREVIEW_LINES,
        )


class BashOutputRenderer(_BackgroundTaskCompanionRenderer):
    name = "bash_output"


class ShellOutputRenderer(_BackgroundTaskCompanionRenderer):
    name = "shell_output"


class BashKillRenderer(_BackgroundTaskCompanionRenderer):
    name = "bash_kill"


class ShellKillRenderer(_BackgroundTaskCompanionRenderer):
    name = "shell_kill"


# ── light ────────────────────────────────────────────────────────────────────


class CalculatorRenderer(ToolRenderer):
    name = "calculator"

    def render_call(self, ctx):
        expr = str(ctx.arguments.get("expression", ""))
        return _tool_head(ctx.name or self.name, _compact_text(expr))

    def render_result(self, ctx):
        if _is_error_result(ctx):
            return _safe_error_block(ctx.name or self.name, ctx)
        return info_line(ctx.name or self.name, extra=_compact_text(ctx.result_text.strip() or "(empty)"))


class CalculateAliasRenderer(CalculatorRenderer):
    name = "calculate"


class GetCurrentTimeRenderer(ToolRenderer):
    name = "get_current_time"
    quiet_result_on_ok = False

    def render_call(self, ctx):
        fmt = ctx.arguments.get("format")
        if fmt:
            return _tool_head("get_current_time", f"format {_compact_text(str(fmt))}")
        return _tool_head("get_current_time")

    def render_result(self, ctx):
        if _is_error_result(ctx):
            return _safe_error_block("get_current_time", ctx)
        return info_line("get_current_time", extra=ctx.result_text.strip())


class TextCountRenderer(ToolRenderer):
    name = "text_count"

    def render_call(self, ctx):
        text = str(ctx.arguments.get("text", "") or "")
        extra = f"{len(text)} chars"
        substring = ctx.arguments.get("substring")
        if isinstance(substring, str) and substring:
            extra = f"{extra} {GLYPHS['label_sep']} substring {_compact_text(substring, 32)}"
        return _tool_head("text_count", extra)

    def render_result(self, ctx):
        if _is_error_result(ctx):
            return _safe_error_block("text_count", ctx)
        data = _parse_json_object(ctx.result_text)
        if not isinstance(data, dict):
            return _result_block("text_count", "ok", ctx.result_text, kind="ok", lang="json")
        parts = [
            f"{data.get('characters', 0)} chars",
            f"{data.get('words', 0)} words",
            f"{data.get('lines', 0)} lines",
        ]
        if "substring_occurrences" in data:
            parts.append(f"substring {data.get('substring_occurrences', 0)}")
        return info_line("text_count", extra=f" {GLYPHS['label_sep']} ".join(parts))


class DateMathRenderer(ToolRenderer):
    name = "date_math"

    def render_call(self, ctx):
        operation = str(ctx.arguments.get("operation", "") or "")
        date_value = str(ctx.arguments.get("date_value", "") or "")
        return _tool_head("date_math", f"{operation} {GLYPHS['label_sep']} {date_value}".strip())

    def render_result(self, ctx):
        if _is_error_result(ctx):
            return _safe_error_block("date_math", ctx)
        data = _parse_json_object(ctx.result_text)
        if not isinstance(data, dict):
            return _result_block("date_math", "ok", ctx.result_text, kind="ok", lang="json")
        operation = str(data.get("operation", "") or "")
        if operation == "add_days":
            extra = (
                f"{data.get('input', '')} + {data.get('days', 0)}d = {data.get('result', '')} "
                f"{GLYPHS['label_sep']} {data.get('weekday', '')}"
            )
        elif operation == "diff_days":
            extra = f"{data.get('date_value', '')} to {data.get('other_date', '')} = {data.get('days', 0)} days"
        elif operation == "weekday":
            extra = f"{data.get('date', '')} {GLYPHS['label_sep']} {data.get('weekday', '')}"
        else:
            extra = _compact_text(ctx.result_text)
        return info_line("date_math", extra=extra.strip())


class HashTextRenderer(ToolRenderer):
    name = "hash_text"

    def render_call(self, ctx):
        text = str(ctx.arguments.get("text", "") or "")
        algorithm = str(ctx.arguments.get("algorithm", "sha256") or "sha256")
        return _tool_head("hash_text", f"{algorithm} {GLYPHS['label_sep']} {len(text.encode('utf-8'))} bytes")

    def render_result(self, ctx):
        if _is_error_result(ctx):
            return _safe_error_block("hash_text", ctx)
        data = _parse_json_object(ctx.result_text)
        if not isinstance(data, dict):
            return _result_block("hash_text", "ok", ctx.result_text, kind="ok")
        algorithm = str(data.get("algorithm", "") or "")
        byte_count = data.get("bytes", 0)
        digest = str(data.get("hex", "") or "")
        head = info_line("hash_text", extra=f"{algorithm} {GLYPHS['label_sep']} {byte_count} bytes")
        body = Text(f"  {digest}", style="accent") if digest else Text("")
        return Group(head, body) if digest else head


class JsonParseRenderer(ToolRenderer):
    name = "json_parse"

    def render_call(self, ctx):
        text = str(ctx.arguments.get("text", "") or "")
        path = str(ctx.arguments.get("path", "") or "")
        extra = f"{len(text)} chars"
        if path:
            extra = f"{extra} {GLYPHS['label_sep']} path {path}"
        return _tool_head("json_parse", extra)

    def render_result(self, ctx):
        if _is_error_result(ctx):
            return _safe_error_block("json_parse", ctx)
        data = _parse_json_object(ctx.result_text)
        if not isinstance(data, dict):
            return _result_block("json_parse", "ok", ctx.result_text, kind="ok", lang="json")
        json_type = str(data.get("type", "") or "json")
        path = str(data.get("path", "") or "")
        value = data.get("value")
        extra = json_type
        if path:
            extra = f"{extra} {GLYPHS['label_sep']} {path}"
        head = info_line("json_parse", extra=extra)
        value_text = _json_value_summary(value)
        return Group(head, Text(f"  value {GLYPHS['label_sep']} {value_text}", style="muted"))


class RegexMatchRenderer(ToolRenderer):
    name = "regex_match"

    def render_call(self, ctx):
        pattern = str(ctx.arguments.get("pattern", "") or "")
        text = str(ctx.arguments.get("text", "") or "")
        extra = f"/{_compact_text(pattern, 48)}/ {GLYPHS['label_sep']} {len(text)} chars"
        if ctx.arguments.get("ignore_case"):
            extra = f"{extra} {GLYPHS['label_sep']} ignore case"
        return _tool_head("regex_match", extra)

    def render_result(self, ctx):
        if _is_error_result(ctx):
            return _safe_error_block("regex_match", ctx)
        data = _parse_json_object(ctx.result_text)
        if not isinstance(data, dict):
            return _result_block("regex_match", "ok", ctx.result_text, kind="ok", lang="json")
        count = int(data.get("match_count_returned", 0) or 0)
        matched = bool(data.get("matched"))
        truncated = bool(data.get("truncated"))
        extra = "no matches" if not matched else f"{count} match{'es' if count != 1 else ''}"
        if truncated:
            extra = f"{extra} {GLYPHS['label_sep']} truncated"
        head = info_line("regex_match", extra=extra)
        matches = data.get("matches")
        if not isinstance(matches, list) or not matches:
            return head
        body = Text()
        for index, match in enumerate(matches[:5], start=1):
            if index > 1:
                body.append("\n")
            span = match.get("span") if isinstance(match, dict) else None
            snippet = match.get("match", "") if isinstance(match, dict) else ""
            body.append(f"  {index}. ", style="subtle")
            if isinstance(span, list) and len(span) == 2:
                body.append(f"{span[0]}..{span[1]} ", style="muted")
            body.append(_compact_text(str(snippet), 80), style="body")
        omitted = len(matches) - 5
        if omitted > 0:
            body.append(f"\n  ... {omitted} more match(es)", style="muted")
        return Group(head, body)


def _full_args_approval_detail(ctx: ToolRenderContext) -> RenderableType:
    """Approval body listing every argument with its FULL (untruncated) value —
    web tools use this so the complete query / URL and all params stay visible
    before approval, even while the title keeps a concise preview."""
    args = ctx.arguments_for_display
    if not args:
        return Text("(no arguments)", style="muted")
    pairs = [(key, str(value)) for key, value in args.items()]
    return key_value_lines(pairs, key_style="approval.key", val_style="approval.value")


class WebSearchRenderer(ToolRenderer):
    name = "web_search"
    # The call block is suppressed: the merged result carries the query in its
    # head, so the transcript reads as one bash-like block (● head + ⎿ output).
    suppress_call = True
    # Borrow bash's approval form: no │ rail, a tool-blue top rule, and the full
    # argument body below a concise title.
    approval_detail_ruled = False

    def result_bullet_style(self, ctx):
        return "success" if (ctx.status == "ok" or ctx.status == "") else "danger"

    def approval_title_suffix(self, ctx):
        query = str(ctx.arguments.get("query", "") or "")
        return f'"{_compact_text(query, 80)}"' if query else ""

    def render_approval_detail(self, ctx):
        # Concise title, but the body keeps the FULL query and every param.
        return _full_args_approval_detail(ctx)

    def render_call(self, ctx):
        query = str(ctx.arguments.get("query", "") or "")
        max_results = ctx.arguments.get("max_results")
        extra = f'"{_compact_text(query, 80)}"'
        if max_results is not None:
            extra = f"{extra} {GLYPHS['label_sep']} {max_results} results"
        return _tool_head("web_search", extra)

    def render_result(self, ctx):
        if _is_error_result(ctx):
            return _safe_error_block("web_search", ctx, branch=True)
        summary = _parse_web_search_result(ctx.result_text)
        if summary is None:
            return _result_block("web_search", "ok", ctx.result_text, kind="ok", branch=True)
        answer, results = summary
        result_count = len(results)
        sep = f" {GLYPHS['label_sep']} "
        query = str(ctx.arguments.get("query", "") or "")
        extra_parts = [f'"{_compact_text(query, 80)}"'] if query else []
        extra_parts.append(f"{result_count} result{'s' if result_count != 1 else ''}")
        head = info_line("web_search", extra=sep.join(extra_parts))
        body = Text()
        if answer:
            body.append("answer", style="label.tool")
            body.append(sep, style="muted")
            body.append(_compact_text(answer, 120), style="muted")
        for index, (title, url) in enumerate(results[:5], start=1):
            if body.plain:
                body.append("\n")
            domain = urlparse(url).netloc or url
            body.append(f"{index}. ", style="subtle")
            body.append(_compact_text(title, 80), style="body")
            if domain:
                body.append(f"{sep}{domain}", style="muted")
        omitted = result_count - 5
        if omitted > 0:
            body.append(f"\n… {omitted} more result(s)", style="muted")
        if body.plain:
            return Group(head, branch_ruled(body, glyph_style="left_rule.tool"))
        return head


class WebFetchRenderer(ToolRenderer):
    name = "web_fetch"
    # Call block suppressed: the merged result head carries the domain, so the
    # transcript reads as one bash-like block (● head + ⎿ output).
    suppress_call = True
    # Borrow bash's approval form: no │ rail, top rule, full argument body.
    approval_detail_ruled = False

    def result_bullet_style(self, ctx):
        return "success" if (ctx.status == "ok" or ctx.status == "") else "danger"

    def approval_title_suffix(self, ctx):
        url = str(ctx.arguments.get("url", "") or "")
        domain = urlparse(url).netloc or url
        return _compact_text(domain, 80) if domain else ""

    def render_approval_detail(self, ctx):
        # Concise (domain) title, but the body keeps the FULL URL and every param.
        return _full_args_approval_detail(ctx)

    def render_call(self, ctx):
        url = str(ctx.arguments.get("url", "") or "")
        domain = urlparse(url).netloc or url
        extra = _compact_text(domain, 80)
        max_chars = ctx.arguments.get("max_chars")
        if max_chars is not None:
            extra = f"{extra} {GLYPHS['label_sep']} {max_chars} chars"
        return _tool_head("web_fetch", extra)

    def render_result(self, ctx):
        if _is_error_result(ctx):
            return _safe_error_block("web_fetch", ctx, branch=True)
        summary = _parse_web_fetch_result(ctx.result_text)
        if summary is None:
            return _result_block("web_fetch", "ok", ctx.result_text, kind="ok", branch=True)

        sep = f" {GLYPHS['label_sep']} "
        status = summary.get("Status", "")
        content_type = summary.get("Content-Type", "")
        characters = summary.get("Extracted-Characters", "")
        content_truncated = summary.get("Content-Truncated", "").lower() == "true"
        final_url = summary.get("Final URL", "")
        requested = str(ctx.arguments.get("url", "") or "")
        domain = urlparse(final_url or requested).netloc or (final_url or requested)
        # Domain lives in the head now (no duplicate "source" body line).
        extra_parts = [part for part in (_compact_text(domain, 80) if domain else "", status) if part]
        if characters:
            extra_parts.append(f"extracted {characters} chars")
        if content_truncated:
            extra_parts.append("content truncated")
        head = info_line("web_fetch", extra=sep.join(extra_parts))

        body = Text()
        if content_type:
            body.append("type", style="label.tool")
            body.append(sep, style="muted")
            body.append(_compact_text(content_type, 100), style="muted")
        notice = summary.get("Notice", "")
        if notice:
            if body.plain:
                body.append("\n")
            body.append("notice", style="label.tool")
            body.append(sep, style="muted")
            body.append(_compact_text(notice, 140), style="muted")
        content = summary.get("_content", "")
        if content:
            if body.plain:
                body.append("\n")
            body.append(_compact_text(content, 180), style="body")
        if body.plain:
            return Group(head, branch_ruled(body, glyph_style="left_rule.tool"))
        return head


class GitStatusRenderer(ToolRenderer):
    """Show nothing on success — works through the read-only batch tree."""

    name = "git_status"
    quiet_result_on_ok = True

    def render_call(self, ctx):
        return _tool_head("git_status")

    def render_result(self, ctx):
        return _safe_error_block("git_status", ctx) if ctx.status not in ("ok", "") else None


class GitLogRenderer(ToolRenderer):
    name = "git_log"
    quiet_result_on_ok = True

    def render_call(self, ctx):
        from_ref = str(ctx.arguments.get("from_ref", ""))
        if from_ref:
            # Mirror the command layer: an omitted to_ref runs from_ref..HEAD.
            to_ref = str(ctx.arguments.get("to_ref", "")) or "HEAD"
            extra = f"{from_ref}..{to_ref}"
        else:
            ref = str(ctx.arguments.get("ref", "HEAD"))
            extra = ref if ref != "HEAD" else ""
        max_count = ctx.arguments.get("max_count", 20)
        if max_count != 20:
            extra = f"{extra} n={max_count}" if extra else f"n={max_count}"
        if ctx.arguments.get("include_body"):
            extra = f"{extra} include_body" if extra else "include_body"
        return _tool_head("git_log", extra)

    def render_result(self, ctx):
        return _safe_error_block("git_log", ctx) if ctx.status not in ("ok", "") else None


class GitDiffRenderer(ToolRenderer):
    name = "git_diff"
    quiet_result_on_ok = True

    def render_call(self, ctx):
        staged = ctx.arguments.get("staged", False)
        from_ref = str(ctx.arguments.get("from_ref", ""))
        if staged:
            extra = "--staged"
        elif from_ref:
            to_ref = str(ctx.arguments.get("to_ref", ""))
            extra = f"{from_ref}..{to_ref}" if to_ref else from_ref
        else:
            extra = ""
        if ctx.arguments.get("stat"):
            extra = f"{extra} --stat" if extra else "--stat"
        return _tool_head("git_diff", extra)

    def render_result(self, ctx):
        return _safe_error_block("git_diff", ctx) if ctx.status not in ("ok", "") else None


class GitShowRenderer(ToolRenderer):
    name = "git_show"
    quiet_result_on_ok = True

    def render_call(self, ctx):
        ref = str(ctx.arguments.get("ref", "HEAD"))
        extra = f"{ref} --stat" if ctx.arguments.get("stat") else ref
        return _tool_head("git_show", extra)

    def render_result(self, ctx):
        return _safe_error_block("git_show", ctx) if ctx.status not in ("ok", "") else None


class GitRefsRenderer(ToolRenderer):
    name = "git_refs"
    quiet_result_on_ok = True

    def render_call(self, ctx):
        ref_type = str(ctx.arguments.get("ref_type", "all"))
        extra = "" if ref_type == "all" else ref_type
        return _tool_head("git_refs", extra)

    def render_result(self, ctx):
        return _safe_error_block("git_refs", ctx) if ctx.status not in ("ok", "") else None


# ── registry ────────────────────────────────────────────────────────────────


class SkillRenderer(ToolRenderer):
    """Loading a skill is a notable event, but its manual body belongs to the
    model's context, not the transcript — one line in, one line out."""

    name = "skill"

    def render_call(self, ctx):
        return _tool_head("skill", str(ctx.arguments.get("name", "") or "?"))

    def render_result(self, ctx):
        # Loading a skill succeeds silently — the call block already named it,
        # and its manual body belongs to the model's context, not the transcript.
        if _is_error_result(ctx):
            return _safe_error_block("skill", ctx)
        return None


class EnterPlanModeRenderer(ToolRenderer):
    name = "enter_plan_mode"
    # One merged block (bash/web style): a ● head + the task under a ⎿ branch.
    # The call block is suppressed so entering plan mode reads as a single
    # `● EnterPlanMode / ⎿ <task>` block instead of a head plus a marker line.
    suppress_call = True

    def result_bullet_style(self, ctx):
        return "success" if ctx.status == "ok" else "danger"

    def render_call(self, ctx):
        task = _compact_text(str(ctx.arguments.get("task", "") or ""), 80)
        return _tool_head("enter_plan_mode", task)

    def render_result(self, ctx):
        if ctx.status != "ok":
            return _result_block("enter_plan_mode", ctx.status or "error", ctx.result_text, kind="error")
        task = _compact_text(str(ctx.arguments.get("task", "") or ""))
        head = info_line("enter_plan_mode")
        if not task:
            return head
        return Group(head, branch_ruled(Text(task, style="muted"), glyph_style="left_rule.tool"))


def _plan_uri_from_result(result_text: str | None) -> str:
    # The plan tools' ok text carries the target URI ("wrote austere://plans/
    # plan-x.md (12 chars)"); fall back to the namespace prefix if absent.
    for token in (result_text or "").split():
        if token.startswith(PLAN_URI_PREFIX):
            return token
    return PLAN_URI_PREFIX


class WritePlanRenderer(ToolRenderer):
    """Plan drafting succeeds silently: the call block names the target file and
    the review surface is the exit_plan_mode approval panel. The revision diff
    still rides display_diff into persistence (audit, other frontends), but
    re-rendering it here would just repeat what the panel shows."""

    name = "write_plan"

    def render_call(self, ctx):
        # The call head shows the agent-chosen name when present, else the
        # namespace prefix — the specific URI is not echoed on success.
        name = str(ctx.arguments.get("name", "") or "")
        return _tool_head(self.name, name or PLAN_URI_PREFIX)

    def render_result(self, ctx):
        if ctx.status != "ok":
            return _result_block(self.name, ctx.status or "error", ctx.result_text, kind="error")
        return None


class UpdatePlanRenderer(WritePlanRenderer):
    name = "update_plan"


class ExitPlanModeRenderer(ToolRenderer):
    """The plan lives in the plan file; the exit call carries no text. The
    approval panel is the review surface — it renders the file's current
    content from the preview channel — and the timeline call block stays a
    one-line head so the plan body is never dumped twice. The ok result
    carries the approved plan on display_metadata["plan_document"]: after a
    human approval, events suppression collapses the result to one line (the
    panel already showed it); on the unreviewed path (auto approval never
    opens a panel) rendering it here is the user's only view of what was
    approved."""

    name = "exit_plan_mode"

    def render_call(self, ctx):
        return _tool_head("exit_plan_mode", "plan ready for review")

    def render_approval_detail(self, ctx):
        preview = ctx.preview
        if preview is None or getattr(preview, "tool", "") != "exit_plan_mode" or preview.kind == "error":
            error = getattr(preview, "error", "") or "plan file preview unavailable"
            return Text(f"{error} — deny and ask for write_plan", style="danger")
        header = Text(f"plan file {GLYPHS['label_sep']} {preview.path}", style="muted")
        return Group(header, Text(""), CompactMarkdown(preview.content or "(empty plan)"))

    def render_approval_title(self, ctx):
        # The ● is supplied by the approval panel's far-left gutter so the title
        # text stays aligned with the detail body instead of shifting right.
        head = Text()
        head.append(display_tool_name("exit_plan_mode"), style="approval.head")
        head.append(f" {GLYPHS['label_sep']} plan review", style="approval.head")
        path = str(getattr(ctx.preview, "path", "") or "")
        if path:
            uri = f"{PLAN_URI_PREFIX}{PurePath(path).name}"
            head.append(f" {GLYPHS['label_sep']} {uri}", style="approval.head")
        return head

    def approval_title_bullet_style(self, ctx):
        return "approval.head"

    def render_result(self, ctx):
        if ctx.status == "ok":
            head = info_line("exit_plan_mode", extra="plan approved · executing")
            plan_document = ctx.display_metadata.get("plan_document")
            if not isinstance(plan_document, str) or not plan_document.strip():
                return head
            uri = _plan_uri_from_result(ctx.result_text)
            header = Text(f"plan file {GLYPHS['label_sep']} {uri}", style="muted")
            return Group(
                head,
                Text(""),
                left_ruled(
                    Group(header, Text(""), CompactMarkdown(plan_document)),
                    rule_style="left_rule.tool",
                ),
            )
        if ctx.status == "denied":
            return status_line("denied", "exit_plan_mode", extra="plan not approved")
        return _result_block("exit_plan_mode", ctx.status or "error", ctx.result_text, kind="error")


class AskUserQuestionRenderer(ToolRenderer):
    """The live wizard is erased once answered, so the transcript keeps the
    durable record: a ● head with every question and its answer hung under a
    single ⎿ branch (one connector, continuation lines just indented)."""

    name = "ask_user_question"
    suppress_call = True

    def render_result(self, ctx):
        if _is_error_result(ctx):
            return _safe_error_block("ask_user_question", ctx, branch=True)
        rows = _ask_question_answer_rows(ctx)
        if not rows:
            return info_line("ask_user_question", extra="answered")
        body = Text()
        for index, (title, answer) in enumerate(rows):
            if index:
                body.append("\n")
            body.append(title, style="muted")
            body.append("：")
            body.append(_compact_text(answer, 120), style="body")
        return Group(info_line("ask_user_question"), branch_ruled(body, glyph_style="left_rule.tool"))

    def result_bullet_style(self, ctx):
        return "danger" if _is_error_result(ctx) else "success"

    def render_denied(self, ctx):
        # Canceled question: same shape as a success/error block — a red ● head
        # with the denial reason on its own ⎿ line.
        text = " ".join((ctx.result_text or "").split()) or "user question canceled"
        return Group(
            info_line("ask_user_question"),
            branch_ruled(Text(text, style="danger"), glyph_style="left_rule.danger"),
        )


def _ask_question_answer_rows(ctx: ToolRenderContext) -> list[tuple[str, str]]:
    """Pair each answered question's title with its answer for the ⎿ branch.

    Titles come from the invocation arguments (`question`/`text`, keyed by the
    same id the tool result uses — explicit `id` or the positional `q<n>`);
    answers come from the tool result's `- <id>: <text>` lines."""
    titles: dict[str, str] = {}
    questions = ctx.arguments.get("questions")
    if isinstance(questions, list):
        for index, question in enumerate(questions, start=1):
            if not isinstance(question, dict):
                continue
            qid = str(question.get("id") or f"q{index}")
            titles[qid] = str(question.get("question") or question.get("text") or "").strip() or qid
    rows: list[tuple[str, str]] = []
    for line in (ctx.result_text or "").splitlines():
        if line.startswith("- ") and ":" in line:
            qid, answer = line[2:].split(":", 1)
            rows.append((titles.get(qid.strip(), qid.strip()), answer.strip()))
    return rows


class ExploreRenderer(ToolRenderer):
    """派生只读探索子 agent —— 一次调用一个合并块,与 bash 同语法。

    explore 本来就是「跑很久、流进度、产出一段文本」的工具:`task_summary` 占 bash
    的 explanation 位(头行、紧跟工具名),结论挂 ⎿,子 run 成本
    (model/steps/tools/tokens/cache/时长,来自 display_metadata["subagent"])占头部的
    exit/耗时位——委托成本必须对用户可见(doc/subagent_design.md §9 结论 2 的计量
    失真教训),失败与超时的部分回流同样带价签。进度行只是运行期表面,结论由这个
    块承载。

    `task` 原文不占展示位:它是写给子 agent 的规格文(路径、约束、什么不在范围
    内),截成一行后只剩残片。它留在工具日志与审批面板里,人面上由摘要代表。

    结论正文按 markdown 渲染:它是子 agent 写给人看的散文(带 file:line 锚点、
    Open questions 小节),与正文流、exit_plan_mode 的计划书同族,而不是机器输出。
    """

    name = "explore"
    result_supersedes_call = True
    merged_execution = True
    # The trail is one line per sub-run tool call, rendered in the main agent's
    # own read grammar — so it takes the main agent's own budget for the same
    # thing. The head already carries the running total; more lines below it
    # only repeat the prefix and push the prompt down.
    live_output_max_lines = READ_BATCH_RECENT_OPS
    # The sync path's only progress signal is this trail; counting it gives the
    # live head the same `N tools` the background panel pulls from the registry.
    live_tool_call_marker = SUBAGENT_TOOL_CALL_MARKER

    def is_merged_execution(self, ctx: ToolRenderContext) -> bool:
        # Background spawn (the default) returns a task id immediately: a
        # normal small block, progress lives in the `subagent` chip's group and
        # the conclusion arrives as a SUBAGENT_TASK_NOTIFIED block. Only the
        # sync path holds its call for the single merged completion.
        #
        # Judge by the RESULT metadata when present — it says what actually
        # ran. Arguments alone misclassify replays of runs saved before the
        # background feature (no run_in_background key, yet the call ran
        # sync) and registry-less sync fallbacks. At the live hold point
        # (POLICY_DECIDED precedes the result) an omitted key is ambiguous:
        # whether it means "background default" depends on the wiring
        # (registry present or not), which the renderer cannot see. Resolve
        # ambiguity toward HOLDING — a held block is reversible: the
        # completion either renders the merged block (sync run, live box
        # meanwhile) or, via result_supersedes_call, drops the held block a
        # beat later for the compact spawn confirmation.
        metadata = ctx.display_metadata
        if isinstance(metadata.get("subagent_background"), dict):
            return False
        if isinstance(metadata.get("subagent"), dict):
            return True
        return not bool(ctx.arguments.get("run_in_background", False))

    def _label(self, ctx: ToolRenderContext) -> str:
        """The exploration's name on every human-facing surface.

        `task_summary` is required, so the fallback exists for ONE case:
        replaying a run saved before the argument existed. Those calls have no
        summary and no longer render the task either, so without it a historical
        block would not say a word about what it explored.

        Capped at the registry's own bound for this label (`TASK_BRIEF_LIMIT`,
        the single literal): a background block's head and a sync block's head
        show the same kind of string and must not bound it differently. The head
        is a wrapping Text in the transcript, so an uncapped fallback — the first
        line of a task, which is often the whole spec — would wrap into a
        paragraph.
        """
        args = ctx.arguments_for_display
        summary = str(args.get("task_summary", "") or "")
        if not summary.strip():
            summary = str(args.get("task", "") or "").strip().split("\n")[0]
        label = " ".join(summary.split())
        if len(label) > TASK_BRIEF_LIMIT:
            label = label[: TASK_BRIEF_LIMIT - 1] + "…"
        return label

    def live_head_suffix(self, ctx):
        # Same string the committed heads carry, from the same builder — bash's
        # explanation and this are the same slot on the same grammar.
        return self._label(ctx)

    def execution_ok(self, ctx: ToolRenderContext) -> bool:
        """Whether the delegation reads as a success. Unlike the execution
        tools there is no exit code — a partial/timeout reflux is already
        encoded in the tool status."""
        return ctx.status == "ok" or ctx.status == ""

    def result_bullet_style(self, ctx):
        # Every other explore block carries a ● (the sync merged completion and
        # the background completion notice both get one from the events layer);
        # without this the background spawn confirmation — the DEFAULT path in
        # the tty CLI — would be the one explore block sitting 2 columns left of
        # its neighbors. A spawn has only STARTED, so it takes the machine-view
        # tool hue: green would claim the exploration already finished well.
        if not self.execution_ok(ctx):
            return "danger"
        if isinstance(ctx.display_metadata.get("subagent_background"), dict):
            return "tool"
        return "success"

    def _head(self, ctx: ToolRenderContext) -> Text:
        # `Explore · <summary>`, the same position and style bash gives its
        # explanation (execution_call_head) — one grammar for both.
        head = _tool_head(self.name)
        label = self._label(ctx)
        if label:
            head.append(f" {GLYPHS['label_sep']} ", style="muted")
            head.append(label, style="label.tool")
        return head

    def render_call(self, ctx):
        # Degraded paths only (denial, crash flush): the merged completion block
        # supersedes this one, so it never doubles up on the normal path.
        return self._head(ctx)

    def render_result(self, ctx):
        spawn = ctx.display_metadata.get("subagent_background")
        if isinstance(spawn, dict) and (ctx.status == "ok" or ctx.status == ""):
            # Background spawn confirmation: one head line. The promise prose in
            # the result text is model-facing; the reader gets the conclusion
            # later as the completion-notice block.
            head = self._head(ctx)
            sep = f" {GLYPHS['label_sep']} "
            task_id = str(spawn.get("task_id", "") or "")
            head.append(sep, style="muted")
            head.append(f"task {task_id}" if task_id else "background", style="muted")
            if task_id:
                head.append(sep, style="muted")
                head.append("background", style="muted")
            return head
        return self.render_merged_result(ctx)

    def render_merged_result(
        self,
        ctx: ToolRenderContext,
        *,
        note: Text | None = None,
        duration_ms: int | None = None,
    ) -> RenderableType:
        """One block for the whole delegation: head (summary + cost folded in)
        and the conclusion. The single completion path — live and replay alike."""
        ok = self.execution_ok(ctx)
        head = self._head(ctx)
        sep = f" {GLYPHS['label_sep']} "
        if note is not None and note.plain:
            head.append(sep, style="muted")
            head.append_text(note)
        if not ok:
            # Failure stays loud even folded into the merged head.
            head.append(sep, style="muted")
            head.append(ctx.status if ctx.status not in ("", "ok") else "error", style="danger")
        cost = self._cost_summary(ctx, duration_ms=duration_ms)
        if cost:
            head.append(sep, style="muted")
            head.append(cost, style="muted")

        rows: list[RenderableType] = [head]
        body = self._conclusion_body(ctx, ok=ok)
        if body is not None:
            glyph_style = "left_rule.tool" if ok else "left_rule.danger"
            rows.append(Padding(branch_ruled(body, glyph_style=glyph_style), (0, 0, 0, 2)))
        # 同步落盘的答案 URI(austere://subagent/…)——与后台完成通知的 URI 行
        # 同款式;replay 经持久化的 display_metadata 自动生效。
        meta = ctx.display_metadata.get("subagent")
        uri = str(meta.get("uri", "") or "") if isinstance(meta, dict) else ""
        if uri:
            rows.append(Padding(Text(uri, style="muted"), (0, 0, 0, 4)))
        return Group(*rows)

    @staticmethod
    def _conclusion_body(ctx: ToolRenderContext, *, ok: bool) -> RenderableType | None:
        text = ctx.result_text or ""
        if not any(line.strip() for line in text.splitlines()):
            return None
        if not ok:
            # Head-first, never tail: a partial/timeout reflux LEADS with its
            # reason ("[subagent did not finish: …]"), the opposite of a failed
            # command's trailing traceback.
            return _ClampedOutput(text, max_lines=_EXPLORE_RESULT_PREVIEW_LINES, style="danger")
        return _ClampedMarkdown(text, max_lines=_EXPLORE_RESULT_PREVIEW_LINES)

    @staticmethod
    def _cost_summary(ctx: ToolRenderContext, *, duration_ms: int | None = None) -> str:
        meta = ctx.display_metadata.get("subagent")
        return subagent_cost_summary(meta, fallback_duration_ms=duration_ms)


class SubagentKillRenderer(_BackgroundTaskCompanionRenderer):
    """停止后台探索子 agent —— bash_kill 的同族,共用后台伴生工具的块语法。

    两者严格同构:同一个 `task_id` 参数、同一条「一行状态消息」结果,所以共用
    同一个基类而不是自成一格。没有它就落到 generic renderer,那是这个语法体系
    里唯一一块把参数摊成 `│ key: value` 表格、把同一个 task id 在 call 与
    result 两块里各打一遍、且头行不带 ● 因而比左右邻居左移两列的块。
    """

    name = "subagent_kill"


def is_explore_background_spawn(ctx: ToolRenderContext) -> bool:
    """Whether this explore result is a background spawn confirmation.

    events.py batches these so the spawns of ONE tool batch fold into one block:
    a batch of parallel delegations is a single act, and one head line per spawn
    turns it into a wall of near-identical lines.
    """
    return (
        ctx.name == "explore"
        and ctx.status in ("", "ok")
        and isinstance(ctx.display_metadata.get("subagent_background"), dict)
    )


def render_explore_spawn_batch(contexts: list[ToolRenderContext]) -> RenderableType:
    """One block for a batch of background spawns: a counted head with each
    delegation hung under its own ⎿.

    The head drops the per-task detail (the summaries differ, so no shared one
    exists) and the rows drop the tool name and the `background` word (the head
    said both). A lone spawn never reaches here — it keeps the single head line
    that carries its summary and task id inline.
    """
    renderer = get_renderer("explore")
    sep = f" {GLYPHS['label_sep']} "
    head = _tool_head("explore")
    head.append(sep, style="muted")
    head.append(f"{len(contexts)} explorations", style="muted")
    head.append(sep, style="muted")
    head.append("background", style="muted")
    rows: list[RenderableType] = [head]
    for ctx in contexts:
        spawn = ctx.display_metadata.get("subagent_background")
        task_id = str(spawn.get("task_id", "") or "") if isinstance(spawn, dict) else ""
        # 摘要取正文色,只在这里:折叠行没有工具名打头(头行说过了),整行就是
        # 内容本身,tool 蓝会把「标签」语气加到一行纯内容上。带工具名的头行
        # (_head / 完成通知)仍是 `Explore · <摘要>` 一整段 label.tool。
        row = Text(renderer._label(ctx), style="body")
        if task_id:
            row.append(sep, style="muted")
            row.append(f"task {task_id}", style="muted")
        rows.append(Padding(branch_ruled(row, glyph_style="left_rule.tool"), (0, 0, 0, 2)))
    return Group(*rows)


def render_subagent_notice(task: SubagentNoticeTask) -> RenderableType:
    """后台子代理完成通知块:与同步合并块同语法(头行摘要 + 成本条 +
    ⎿ 结论摘要),外加一行 austere://subagent/ URI 指向全文。"""
    ok = task.status == "completed"
    head = _tool_head("explore")
    sep = f" {GLYPHS['label_sep']} "
    if task.task:
        # 与同步块同位同样式:摘要紧跟工具名。`task` 字段装的一直是注册表
        # spawn 时算好的 brief(现在即 task_summary),不是委托原文。
        head.append(sep, style="muted")
        head.append(task.task, style="label.tool")
    if task.task_id:
        head.append(sep, style="muted")
        head.append(f"task {task.task_id}", style="muted")
    if not ok:
        head.append(sep, style="muted")
        head.append(task.status or "error", style="danger")
    cost = subagent_cost_summary(task.cost)
    if cost:
        head.append(sep, style="muted")
        head.append(cost, style="muted")
    rows: list[RenderableType] = [head]
    summary = task.summary.strip()
    if summary:
        glyph_style = "left_rule.tool" if ok else "left_rule.danger"
        body: RenderableType = (
            _ClampedMarkdown(summary, max_lines=_EXPLORE_RESULT_PREVIEW_LINES)
            if ok
            # 失败摘要以 reason 开头,head-first 与同步路径一致。
            else _ClampedOutput(summary, max_lines=_EXPLORE_RESULT_PREVIEW_LINES, style="danger")
        )
        rows.append(Padding(branch_ruled(body, glyph_style=glyph_style), (0, 0, 0, 2)))
    if task.uri:
        rows.append(Padding(Text(task.uri, style="muted"), (0, 0, 0, 4)))
    return Group(*rows)


def subagent_cost_summary(meta: object, *, fallback_duration_ms: int | None = None) -> str:
    """委托成本条:同步合并块与后台完成通知块共用同一形状
    (outcome_cost_metadata 的 dict)。"""
    if not isinstance(meta, dict):
        meta = {}
    parts: list[str] = []
    model = str(meta.get("model") or "")
    if model:
        parts.append(model)
    steps = meta.get("steps")
    if isinstance(steps, int) and steps > 0:
        parts.append(f"{steps} steps")
    tool_calls = meta.get("tool_calls")
    if isinstance(tool_calls, int) and tool_calls > 0:
        parts.append(f"{tool_calls} tools")
    usage = meta.get("usage")
    if isinstance(usage, dict):
        total = usage.get("total_tokens")
        if isinstance(total, int) and total > 0:
            parts.append(f"{total:,} tokens")
        rate = usage.get("cache_hit_rate")
        if isinstance(rate, (int, float)):
            parts.append(f"cache {rate:.0%}")
    # A sub-run is turn-scale, so it takes the turn marker's elapsed format
    # (`41s` / `1m 27s`), not the execution tools' millisecond count. The
    # call's wall time is the fallback when the outcome carried no metering
    # (a spawn that failed before producing an outcome).
    duration = meta.get("duration_ms")
    if not isinstance(duration, int) or duration <= 0:
        duration = fallback_duration_ms if isinstance(fallback_duration_ms, int) and fallback_duration_ms > 0 else None
    if duration is not None:
        parts.append(format_elapsed(duration / 1000))
    return f" {GLYPHS['label_sep']} ".join(parts)


class _TaskToolRenderer(ToolRenderer):
    """Task tools surface in the pinned live task panel, so successful calls
    render nothing at all; only failures reach the transcript."""

    suppress_call = True

    def render_result(self, ctx: ToolRenderContext) -> RenderableType | None:
        if _is_error_result(ctx):
            return _safe_error_block(ctx.name, ctx)
        return None


_REGISTRY: dict[str, ToolRenderer] = {}
_GENERIC = ToolRenderer()


def register(renderer: ToolRenderer) -> ToolRenderer:
    _REGISTRY[renderer.name] = renderer
    return renderer


def get_renderer(name: str) -> ToolRenderer:
    return _REGISTRY.get(name, _GENERIC)


def _tool_head(name: str, extra: str = "") -> Text:
    head = Text()
    head.append(display_tool_name(name), style="label.tool")
    if extra:
        head.append(f" {GLYPHS['label_sep']} ", style="muted")
        head.append(extra, style="muted")
    return head


def _register_builtins() -> None:
    for renderer in (
        ReadFileRenderer(),
        FindFilesRenderer(),
        ListDirectoryRenderer(),
        GrepRenderer(),
        RgRenderer(),
        FileInfoRenderer(),
        WriteFileRenderer(),
        UpdateFileRenderer(),
        RunBashRenderer(),
        BashAliasRenderer(),
        ShellRenderer(),
        BashOutputRenderer(),
        ShellOutputRenderer(),
        BashKillRenderer(),
        ShellKillRenderer(),
        CalculatorRenderer(),
        CalculateAliasRenderer(),
        GetCurrentTimeRenderer(),
        TextCountRenderer(),
        RegexMatchRenderer(),
        JsonParseRenderer(),
        DateMathRenderer(),
        HashTextRenderer(),
        WebSearchRenderer(),
        WebFetchRenderer(),
        GitStatusRenderer(),
        GitLogRenderer(),
        GitDiffRenderer(),
        GitShowRenderer(),
        GitRefsRenderer(),
        SkillRenderer(),
        EnterPlanModeRenderer(),
        WritePlanRenderer(),
        UpdatePlanRenderer(),
        ExitPlanModeRenderer(),
        AskUserQuestionRenderer(),
        ExploreRenderer(),
        SubagentKillRenderer(),
    ):
        register(renderer)
    for name in TASK_TOOL_NAMES:
        renderer = _TaskToolRenderer()
        renderer.name = name
        register(renderer)


_register_builtins()


# ── helpers ─────────────────────────────────────────────────────────────────


def _preview_value(value: Any) -> str:
    if isinstance(value, str):
        if "\n" in value or len(value) > 120:
            return f"<{len(value)} chars>"
        return value
    if isinstance(value, (int, float, bool)) or value is None:
        return repr(value)
    if isinstance(value, list):
        return f"<list len={len(value)}>"
    if isinstance(value, dict):
        try:
            return json.dumps(value, ensure_ascii=False)[:120]
        except Exception:
            return f"<dict keys={len(value)}>"
    return str(value)[:120]


def _compact_text(value: str, limit: int = 120) -> str:
    text = " ".join((value or "").split())
    if len(text) <= limit:
        return text
    return f"{text[: max(0, limit - 1)]}..."


def _parse_json_object(text: str) -> Any:
    try:
        return json.loads(text)
    except Exception:
        return None


def _is_error_result(ctx: ToolRenderContext) -> bool:
    return ctx.status != "ok" or (ctx.result_text or "").lstrip().startswith("Error:")


def _safe_error_block(name: str, ctx: ToolRenderContext, *, branch: bool = False) -> RenderableType:
    status = ctx.status if ctx.status != "ok" else "error"
    return _result_block(name, status, ctx.result_text, kind="error", branch=branch)


def _json_value_summary(value: Any) -> str:
    if isinstance(value, dict):
        return f"<dict keys={len(value)}>"
    if isinstance(value, list):
        return f"<list len={len(value)}>"
    if isinstance(value, str):
        return _compact_text(value, 120)
    return _compact_text(json.dumps(value, ensure_ascii=False), 120)


def _parse_web_search_result(text: str) -> tuple[str, list[tuple[str, str]]] | None:
    if "[Answer]" not in text and "[Results]" not in text:
        return None

    answer = ""
    if "[Answer]" in text:
        answer_part = text.split("[Answer]", 1)[1]
        answer = answer_part.split("[Results]", 1)[0].strip()

    results: list[tuple[str, str]] = []
    if "[Results]" in text:
        results_part = text.split("[Results]", 1)[1].strip()
        chunks = re.split(r"\n(?=\d+\. )", results_part)
        for chunk in chunks:
            lines = [line.strip() for line in chunk.splitlines() if line.strip()]
            if not lines:
                continue
            title = re.sub(r"^\d+\.\s*", "", lines[0]).strip() or "(no title)"
            url = ""
            for line in lines[1:]:
                if line.startswith("URL:"):
                    url = line.removeprefix("URL:").strip()
                    break
            results.append((title, url))
    return answer, results


def _parse_web_fetch_result(text: str) -> dict[str, str] | None:
    if "[Fetch]" not in text or "[Content]" not in text:
        return None
    fetch_part, content = text.split("[Content]", 1)
    summary: dict[str, str] = {}
    for raw_line in fetch_part.splitlines():
        line = raw_line.strip()
        if not line or line == "[Fetch]" or ":" not in line:
            continue
        key, value = line.split(":", 1)
        summary[key.strip()] = value.strip()
    summary["_content"] = content.strip()
    return summary


def _strip_exit_code(text: str) -> tuple[int | None, str]:
    lines = (text or "").splitlines()
    if not lines:
        return None, text or ""
    match = _EXIT_CODE_RE.match(lines[-1].strip())
    if match:
        return int(match.group(1)), "\n".join(lines[:-1])
    return None, text


def _result_block(
    name: str,
    status: str,
    text: str,
    *,
    extra: str = "",
    kind: str = "ok",
    lang: str | None = None,
    branch: bool = False,
    max_lines: int | None = None,
) -> RenderableType | None:
    """Keeps the FIRST preview lines, with a `… N more line(s)` footer below.

    `branch=True` hangs the body under a single ⎿ connector (no │ rail, no
    blank line) so the bash-family background companions match the execution
    tool's command → output grammar. `max_lines` overrides the default preview
    budget (background task output stays short like the execution preview)."""
    head = info_line(name, extra=extra) if kind == "ok" else status_line(status, name, extra=extra)
    body_lines = (text or "").splitlines() or [""]
    limit = max_lines if max_lines is not None else _RESULT_PREVIEW_LINES
    preview = body_lines[:limit]
    omitted = len(body_lines) - len(preview)

    rule_style = {
        "ok": "left_rule.tool",
        "error": "left_rule.danger",
    }.get(kind, "left_rule.tool")

    if not preview or all(not line.strip() for line in preview):
        # Success with no output is silent (like a shell); an error head still
        # shows so a failure is never swallowed.
        return None if kind == "ok" else head

    body_text = "\n".join(preview)
    if lang and kind == "ok":
        body: RenderableType = Syntax(
            body_text,
            lang,
            theme="ansi_dark",
            background_color="default",
            line_numbers=False,
            word_wrap=False,
        )
    else:
        text_style = "body" if kind == "ok" else "danger"
        body = Text(body_text, style=text_style)

    parts: list[RenderableType] = [body]
    if omitted > 0:
        parts.append(Text(f"… {omitted} more line(s)", style="muted"))

    if branch:
        return Group(head, branch_ruled(Group(*parts), glyph_style=rule_style))
    return Group(head, Text(""), left_ruled(Group(*parts), rule_style=rule_style))


_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def _parse_unified_rows(diff_text: str) -> list[tuple[str, str, str, str]]:
    """Parse a unified diff into (old_no, new_no, sign, text) rows.

    `sign` is "+", "-", " " (context) or "gap" (hunk boundary marker). Line
    numbers come from the hunk headers, so they are the real file line numbers.
    """
    rows: list[tuple[str, str, str, str]] = []
    old_no = new_no = 0
    in_hunk = False
    for line in diff_text.splitlines():
        if line.startswith("@@"):
            match = _HUNK_RE.match(line)
            if match:
                if rows:
                    rows.append(("", "", "gap", ""))
                old_no, new_no = int(match.group(1)), int(match.group(2))
                in_hunk = True
            continue
        if not in_hunk or line.startswith(("--- ", "+++ ")):
            continue
        if line.startswith("+"):
            rows.append(("", str(new_no), "+", line[1:]))
            new_no += 1
        elif line.startswith("-"):
            rows.append((str(old_no), "", "-", line[1:]))
            old_no += 1
        else:
            text = line[1:] if line.startswith(" ") else line
            rows.append((str(old_no), str(new_no), " ", text))
            old_no += 1
            new_no += 1
    return rows


def _line_no(old_no: str, new_no: str, sign: str) -> str:
    """Single-column line number: old number for removals, new number otherwise."""
    return old_no if sign == "-" else new_no


def _capped_diff_rows(
    rows: list[tuple[str, str, str, str]], cap: int | None
) -> tuple[list[tuple[int, tuple[str, str, str, str]]], int]:
    """Select the rows a capped diff render shows, as (original_index, row).

    Plain prefix truncation is wrong for the whole-file-rewrite shape a
    write_file overwrite produces: the unified diff lists every "-" row before
    every "+" row, so the first `cap` rows would be deletions only, hiding the
    written content entirely. When the prefix window has no addition but the
    diff has one, the budget is split — head of the deletions, a gap marker,
    head of the additions. Original indexes key `_diff_emphasis_spans`, which
    is computed over the full row list. Returns (shown, omitted_row_count);
    the synthetic gap marker carries index -1 and is not counted as shown.
    """
    indexed = list(enumerate(rows))
    if cap is None or len(rows) <= cap:
        return indexed, 0
    prefix = indexed[:cap]
    first_plus = next((index for index, (_, _, sign, _) in indexed if sign == "+"), None)
    if first_plus is None or any(row[2] == "+" for _, row in prefix):
        return prefix, len(rows) - cap
    head_budget = cap // 2
    tail = indexed[first_plus : first_plus + cap - head_budget]
    shown = indexed[:head_budget] + [(-1, ("", "", "gap", ""))] + tail
    return shown, len(rows) - head_budget - len(tail)


def _render_review_diff(diff_text: str, cap: int | None = None, lang: str = "text") -> RenderableType:
    """Render a unified diff as a line-numbered, color-coded review (git-style).

    One gutter column holds the line number; removed lines are red and show the
    old number, added lines are green and show the new number. The approval
    panel and update_file results render uncapped (the review surface must show
    the whole change, and targeted edits stay small); write_file result blocks
    pass a cap and rely on the journal / the file on disk for the full change.
    """
    rows = _parse_unified_rows(diff_text)
    if not rows:
        return Text("(no textual diff)", style="muted")
    emphasis_spans = _diff_emphasis_spans(rows)
    width = max(1, *(len(_line_no(old, new, sign)) for old, new, sign, _ in rows))
    shown, omitted = _capped_diff_rows(rows, cap)
    table = Table.grid(padding=(0, 1), expand=True)
    table.add_column(width=width, justify="right", no_wrap=True)
    table.add_column(width=1, no_wrap=True)
    table.add_column(ratio=1, overflow="fold")
    for index, (old_no, new_no, sign, text) in shown:
        if sign == "gap":
            table.add_row(Text("⋮", style="diff.hunk"), Text(""), Text(""))
            continue
        body_style = {"+": "diff.add", "-": "diff.remove"}.get(sign, "diff.context")
        gutter_style = {"+": "diff.add.gutter", "-": "diff.remove.gutter"}.get(sign, "muted")
        row_style = body_style if sign in {"+", "-"} else None
        body = _highlight_diff_text(text, lang)
        emphasis_style = {"+": "diff.add.emphasis", "-": "diff.remove.emphasis"}.get(sign)
        if emphasis_style:
            for start, end in emphasis_spans.get(index, ()):
                body.stylize(emphasis_style, start, end)
        table.add_row(
            Text(_line_no(old_no, new_no, sign), style=gutter_style),
            Text(sign, style=body_style),
            body,
            style=row_style,
        )
    if omitted > 0:
        return Group(table, Text(f"… {omitted} more diff line(s)", style="muted"))
    return table


def _diff_emphasis_spans(rows: list[tuple[str, str, str, str]]) -> dict[int, list[tuple[int, int]]]:
    spans: dict[int, list[tuple[int, int]]] = {}
    index = 0
    while index < len(rows):
        sign = rows[index][2]
        if sign not in {"+", "-"}:
            index += 1
            continue

        block_start = index
        while index < len(rows) and rows[index][2] in {"+", "-"}:
            index += 1
        changed = list(enumerate(rows[block_start:index], start=block_start))
        removals = [(row_index, text) for row_index, (_, _, row_sign, text) in changed if row_sign == "-"]
        additions = [(row_index, text) for row_index, (_, _, row_sign, text) in changed if row_sign == "+"]
        if not removals or not additions:
            for row_index, (_, _, _, text) in changed:
                if text:
                    spans.setdefault(row_index, []).append((0, len(text)))
            continue

        pair_count = min(len(removals), len(additions))
        for offset in range(pair_count):
            old_index, old_text = removals[offset]
            new_index, new_text = additions[offset]
            old_spans, new_spans = _changed_text_spans(old_text, new_text)
            if old_spans:
                spans[old_index] = old_spans
            if new_spans:
                spans[new_index] = new_spans
        for row_index, text in removals[pair_count:] + additions[pair_count:]:
            if text:
                spans.setdefault(row_index, []).append((0, len(text)))
    return spans


def _changed_text_spans(old_text: str, new_text: str) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    old_spans: list[tuple[int, int]] = []
    new_spans: list[tuple[int, int]] = []
    old_tokens = _diff_tokens(old_text)
    new_tokens = _diff_tokens(new_text)
    matcher = difflib.SequenceMatcher(
        a=[token for token, _, _ in old_tokens],
        b=[token for token, _, _ in new_tokens],
        autojunk=False,
    )
    for tag, old_start, old_end, new_start, new_end in matcher.get_opcodes():
        if tag == "equal":
            continue
        old_spans.extend(_token_spans(old_tokens, old_start, old_end))
        new_spans.extend(_token_spans(new_tokens, new_start, new_end))
    return _merge_spans(old_spans), _merge_spans(new_spans)


def _diff_tokens(text: str) -> list[tuple[str, int, int]]:
    return [(match.group(0), match.start(), match.end()) for match in _DIFF_TOKEN_RE.finditer(text)]


def _token_spans(tokens: list[tuple[str, int, int]], start: int, end: int) -> list[tuple[int, int]]:
    selected = tokens[start:end]
    if not selected:
        return []
    non_space = [(token_start, token_end) for token, token_start, token_end in selected if not token.isspace()]
    if non_space:
        return non_space
    return [(selected[0][1], selected[-1][2])]


def _merge_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not spans:
        return []
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if not merged or start > merged[-1][1]:
            merged.append((start, end))
            continue
        previous_start, previous_end = merged[-1]
        merged[-1] = (previous_start, max(previous_end, end))
    return merged


def _highlight_diff_text(text: str, lang: str) -> Text:
    if not text:
        return Text("")
    if lang == "text":
        return Text(text)
    highlighted = Syntax(
        text,
        lang,
        theme="ansi_dark",
        background_color=None,
        line_numbers=False,
        word_wrap=True,
    ).highlight(text)
    if highlighted.plain.endswith("\n"):
        highlighted.rstrip_end(1)
    return highlighted


def _capped_code(text: str, lang: str, cap: int | None = None) -> RenderableType:
    lines = text.splitlines()
    shown_lines = lines if cap is None else lines[:cap]
    code = Syntax(
        "\n".join(shown_lines),
        lang,
        theme="ansi_dark",
        background_color="default",
        line_numbers=True,
        word_wrap=False,
    )
    omitted = len(lines) - len(shown_lines)
    if omitted > 0:
        return Group(code, Text(f"… {omitted} more line(s)", style="muted"))
    return code


def _guess_lang(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    lowered = name.lower()
    lowered_path = path.lower()

    if lowered in ("makefile", "gnumakefile") or lowered.endswith((".mk", ".mak")):
        return "make"
    if lowered in ("dockerfile", "containerfile") or lowered.endswith((".dockerfile",)):
        return "dockerfile"
    if lowered.endswith((".py", ".pyw")):
        return "python"
    if lowered.endswith((".c", ".h")):
        return "c"
    if lowered.endswith((".cc", ".cpp", ".cxx", ".hpp", ".hh", ".hxx")):
        return "cpp"
    if lowered.endswith((".rs",)):
        return "rust"
    if lowered.endswith((".go",)):
        return "go"
    if lowered.endswith((".java",)):
        return "java"
    if lowered.endswith((".cs",)):
        return "csharp"
    if lowered.endswith((".js", ".mjs", ".cjs", ".jsx")):
        return "javascript"
    if lowered.endswith((".ts", ".tsx")):
        return "typescript"
    if lowered.endswith((".html", ".htm")):
        return "html"
    if lowered.endswith((".css",)):
        return "css"
    if lowered.endswith((".scss", ".sass")):
        return "scss"
    if lowered.endswith((".md", ".markdown")):
        return "markdown"
    if lowered.endswith((".json",)):
        return "json"
    if lowered.endswith((".yaml", ".yml")):
        return "yaml"
    if lowered.endswith((".sh", ".bash", ".zsh")):
        return "bash"
    if lowered.endswith((".toml",)):
        return "toml"
    if lowered.endswith((".sql",)):
        return "sql"
    if lowered.endswith((".xml", ".svg")):
        return "xml"
    if lowered.endswith((".rb",)):
        return "ruby"
    if lowered.endswith((".php",)):
        return "php"
    if lowered.endswith((".swift",)):
        return "swift"
    if lowered.endswith((".kt", ".kts")):
        return "kotlin"
    if lowered.endswith((".scala", ".sc")):
        return "scala"
    if lowered.endswith((".lua",)):
        return "lua"
    if lowered.endswith((".r",)):
        return "r"
    if lowered.endswith((".jl",)):
        return "julia"
    if lowered.endswith((".ex", ".exs")):
        return "elixir"
    if lowered.endswith((".erl", ".hrl")):
        return "erlang"
    if lowered.endswith((".dart",)):
        return "dart"
    if lowered.endswith((".pl", ".pm")):
        return "perl"
    if lowered.endswith((".m", ".mm")):
        return "objective-c"
    if lowered.endswith((".zig",)):
        return "zig"
    if lowered.endswith((".nim",)):
        return "nim"
    if lowered.endswith((".ini", ".cfg")):
        return "ini"
    if lowered.endswith((".properties",)):
        return "properties"
    if "nginx" in lowered_path and lowered.endswith(".conf"):
        return "nginx"
    return "text"


def _markdown_body(text: str) -> RenderableType:
    """工具结果中可能含 markdown，按需调用。"""
    return CompactMarkdown(text)
