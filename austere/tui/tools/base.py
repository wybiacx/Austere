"""ToolRenderContext、ToolRenderer 基类与钩子契约，及跨域共享的小 helper。

merged-execution 的鸭子类型契约（`render_merged_result` / `execution_ok`）横跨
`renderers/execution.py`（RunBashRenderer）与 `renderers/subagent.py`
（ExploreRenderer）两个文件，见 `ToolRenderer.merged_execution` 的注释。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from rich.console import RenderableType
from rich.text import Text

from austere.app.frontend import RiskResolution, ToolPreview
from austere.app.output_details import ToolOutputReference
from austere.tui import messages
from austere.tui.blocks import block, result_block
from austere.tui.layout import (
    LABEL_SEP,
    compact,
    count_phrase,
    display_path_arguments,
    display_tool_name,
    key_value_lines,
)

_EXIT_CODE_RE = re.compile(r"^\[exit code: (-?\d+)\]\s*$")

# Tool name → the arguments that are local filesystem paths, as each renderer
# declares them (`ToolRenderer.display_path_keys`). Filled by `registry.register`
# — the registry imports this module, so the lookup cannot go the other way.
# An undeclared tool (generic / MCP) keeps every argument verbatim.
_DISPLAY_PATH_KEYS: dict[str, tuple[str, ...]] = {}


def declare_display_path_keys(name: str, keys: tuple[str, ...]) -> None:
    _DISPLAY_PATH_KEYS[name] = keys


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
    preview: ToolPreview | None = None
    risk_resolution: RiskResolution | None = None
    # 审批阶段 first-party bash/shell 的实际 OS sandbox 状态；其他工具为 None。
    execution_sandboxed: bool | None = None
    # 结果阶段展示 diff：来自 completed 事件 payload 的 display_diff（源自
    # result.display_diff，已持久化），供 live 与 replay 渲染写后 diff。
    display_diff: str = ""
    # 工具特定的 UI 展示载荷（源自 result.display_metadata，已持久化、不进 LLM
    # 投影）：exit_plan_mode 的获批计划正文（"plan_document"）走这里。
    display_metadata: dict[str, Any] = field(default_factory=dict)
    invocation_id: str = ""
    tool_call_id: str = ""
    run_id: str = ""
    output: dict[str, Any] = field(default_factory=dict)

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
            run_id=str(payload.get("run_id") or ""),
            invocation_id=str(payload.get("invocation_id") or ""),
            tool_call_id=str(payload.get("tool_call_id") or ""),
            output=dict(payload["output"]) if isinstance(payload.get("output"), dict) else {},
            display_diff=str(payload.get("display_diff", "") or ""),
            display_metadata=display_metadata,
        )

    def output_reference(self, persisted: object = None) -> ToolOutputReference | None:
        saved = self.output.get("persisted") if persisted is None else persisted
        uri = saved.get("uri") if isinstance(saved, dict) else None
        return ToolOutputReference(self.run_id, uri) if self.run_id and isinstance(uri, str) and uri else None

    @property
    def arguments_for_display(self) -> dict[str, Any]:
        # 路径展示规则在这一处生效（layout/paths.py）：live、审批与回放都经过这里，
        # 持久化的 display_arguments 本身不改。只改写工具声明为本地路径的参数。
        keys = _DISPLAY_PATH_KEYS.get(self.name, ())
        return display_path_arguments(self.display_arguments or self.arguments, keys)


class ToolRenderer:
    """所有 renderer 的基类。子类至少覆盖 `name`。"""

    name: str = "generic"
    # Arguments that are local filesystem paths, displayed relative to the
    # workspace or absolute (layout/paths.py, D53). Opt-in: a same-named
    # argument of another tool (json_parse's `path`) is not a path.
    display_path_keys: tuple[str, ...] = ()
    ansi_output: bool = False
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
    # Content width shared by running output, completed previews and details.
    # None leaves other tools at the available terminal width.
    output_max_width: int | None = None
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
        return block(head, body, form="rule")

    def render_result(self, ctx: ToolRenderContext) -> RenderableType | None:
        ok = ctx.status == "ok" or ctx.status == ""
        if self.quiet_result_on_ok and ok:
            return None

        exit_code, body_text = strip_exit_code(ctx.result_text)
        if not ok:
            return result_block(ctx.name, ctx.status, body_text, kind="error")

        extra = messages.text("tools.result.exit_code", code=exit_code) if exit_code is not None else ""
        return result_block(
            ctx.name,
            "ok",
            body_text,
            extra=extra,
            kind="ok",
        )

    def render_details(self, ctx: ToolRenderContext, *, note=None, duration_ms=None) -> RenderableType | None:
        return None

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
            return Text(messages.text("tools.approval.no_arguments"), style="muted")
        args = ctx.arguments_for_display
        pairs = [(key, preview_value(args[key])) for key in args]
        return key_value_lines(pairs, key_style="approval.key", val_style="approval.value")

    def render_scope_approval_detail(
        self, ctx: ToolRenderContext, *, rule_style: str = "left_rule.tool"
    ) -> RenderableType:
        """Transient out-of-workspace detail; the reviewed record keeps the ordinary layout."""
        return self.render_approval_detail(ctx)

    def render_framed_approval_detail(self, ctx: ToolRenderContext, *, outside_workspace: bool) -> RenderableType:
        """Detail inside the docked approval frame (D53): the frame is the
        boundary and its top border carries the title, so the body has no rail.
        Out of the workspace it is the compact scope detail."""
        if outside_workspace:
            return self.render_scope_approval_detail(ctx)
        return self.render_approval_detail(ctx)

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
            return Text(messages.text("tools.approval.no_arguments"), style="muted")
        pairs = [(key, preview_value(arguments[key])) for key in arguments]
        return key_value_lines(pairs)


class PathToolRenderer(ToolRenderer):
    """Read-only path tools share a target title and non-target argument body."""

    path_argument = "file_path"
    display_path_keys = ("file_path",)

    def approval_title_suffix(self, ctx: ToolRenderContext) -> str:
        return str(ctx.arguments_for_display.get(self.path_argument, ".") or ".")

    def render_approval_detail(self, ctx: ToolRenderContext) -> RenderableType:
        pairs = [
            (key, preview_value(value)) for key, value in ctx.arguments_for_display.items() if key != self.path_argument
        ]
        return key_value_lines(pairs, key_style="approval.key", val_style="approval.value") if pairs else Text()


def tool_head(name: str, extra: str = "") -> Text:
    head = Text()
    head.append(display_tool_name(name), style="label.tool")
    if extra:
        head.append(LABEL_SEP, style="muted")
        head.append(extra, style="muted")
    return head


_PREVIEW_LIMIT = 120


def preview_value(value: Any) -> str:
    """One argument value on one line, spelled as JSON (`true`, `null`,
    `["a", "b"]`) — tool arguments are JSON, not Python objects. A long
    string, a long structure, or any nested one (objects inside a list read
    as a wall of braces) folds to a counted placeholder (`<130 chars>`,
    `<12 items>`, `<4 keys>`) instead of being cut mid-way."""
    if isinstance(value, str):
        if "\n" in value or len(value) > _PREVIEW_LIMIT:
            return f"<{count_phrase(len(value), 'char')}>"
        return value
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = str(value)
    if len(text) <= _PREVIEW_LIMIT and not _is_nested(value):
        return text
    if isinstance(value, (list, tuple)):
        return f"<{count_phrase(len(value), 'item')}>"
    if isinstance(value, dict):
        return f"<{count_phrase(len(value), 'key')}>"
    return compact(text, _PREVIEW_LIMIT)


def _is_nested(value: Any) -> bool:
    if isinstance(value, dict):
        items = value.values()
    elif isinstance(value, (list, tuple)):
        items = value
    else:
        return False
    return any(isinstance(item, (dict, list, tuple)) for item in items)


def is_error_result(ctx: ToolRenderContext) -> bool:
    return ctx.status != "ok" or (ctx.result_text or "").lstrip().startswith("Error:")


def safe_error_block(name: str, ctx: ToolRenderContext, *, branch: bool = False) -> RenderableType:
    status = ctx.status if ctx.status != "ok" else "error"
    return result_block(name, status, ctx.result_text, kind="error", branch=branch)


def strip_exit_code(text: str) -> tuple[int | None, str]:
    lines = (text or "").splitlines()
    if not lines:
        return None, text or ""
    match = _EXIT_CODE_RE.match(lines[-1].strip())
    if match:
        return int(match.group(1)), "\n".join(lines[:-1])
    return None, text
