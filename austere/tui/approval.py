"""审批交互：面板、选单分支与落在 scrollback 里的决策记录。

`TerminalAdapter` 的 ApprovalUI 那一半住在这里，`request_tool_approval` 在 adapter
上只剩两行委托。分文件的理由是「一个文件一个被读取的理由」：改审批面板的人不该
连 turn 生命周期、ticker 与 PromptIO 一起读进来。

`ui` 就是那个 `TerminalAdapter`，刻意不 import 它的类型——边是
`adapter → approval`（是它来调这些函数），反过来 import 回去就成环。二者同在
`austere/tui/` 这一层目录下，读对方的内部成员是同目录兄弟模块的包内约定
（结构守卫按目录放行），与 `controls/input_keys.py` 之于 `controls/input_app.py`
是同一个形状。`ui` 需要提供：`_select_prompt` / `read_prompt` / `print_info` /
`print_error` / `print_blank` / `_display_arguments` /
`_switch_approval_mode_to_auto_edits` /
`remember_bash_prefix_callback` / `_turn_outcome`。
"""

from __future__ import annotations

import inspect
from typing import Any

from prompt_toolkit.formatted_text import AnyFormattedText, StyleAndTextTuples
from rich.cells import cell_len
from rich.console import Group, RenderableType
from rich.rule import Rule
from rich.text import Text

from austere.app.frontend import (
    BASH_APPROVAL_CANCEL_REASON,
    EXIT_PLAN_MODE_TOOL,
    RiskReason,
    RiskResolution,
    SafetyReviewResult,
    SafetyVerdict,
    ToolApprovalResult,
    ToolInvocation,
    derive_bash_approval_pattern,
)
from austere.tui import messages
from austere.tui.blocks import block
from austere.tui.console import AustereConsole, get_console
from austere.tui.controls.frame import FRAME_INSET, TitleFit
from austere.tui.controls.select import ChoiceLabel
from austere.tui.display import get_display
from austere.tui.layout import ELLIPSIS, LABEL_SEP, absolute_display_path, display_tool_name
from austere.tui.menu_header import capture_menu_header
from austere.tui.stream import (
    discard_deferred_tool_call,
    is_read_only_batch_tool,
    print_tool_renderable,
    suppress_next_denied_trace,
    suppress_next_write_result_detail,
)
from austere.tui.stream.approval_record import apply_approval_decision, remember_reviewed_write
from austere.tui.theme import GLYPHS
from austere.tui.tools import ToolRenderContext, get_renderer

# System-level symlink aliases (macOS) whose expansion alone is not worth a
# "Resolved target" line: `/tmp/x` resolving to `/private/tmp/x` says nothing.
_SYSTEM_PATH_ALIASES = (("/tmp", "/private/tmp"), ("/var", "/private/var"), ("/etc", "/private/etc"))


async def request_tool_approval(ui, invocation: ToolInvocation) -> ToolApprovalResult:
    # Auto-approval is handled upstream by ToolExecutor reading the shared
    # policy. If we got here, the current mode does not cover this call.
    get_display().hide()

    ctx = ToolRenderContext(
        name=invocation.tool_name,
        arguments=invocation.arguments,
        display_arguments=ui._display_arguments(invocation.arguments),
        preview=invocation.preview,
        risk_resolution=invocation.risk_resolution,
        execution_sandboxed=invocation.execution_sandboxed,
    )
    renderer = get_renderer(invocation.tool_name)
    detail = renderer.render_approval_detail(ctx)
    safety_line = _safety_review_line(invocation.safety_review)
    if safety_line is not None:
        detail = Group(detail, Text(), safety_line)
    record_detail = detail
    outside_workspace = ctx.risk_resolution is not None and ctx.risk_resolution.reason == RiskReason.OUTSIDE_WORKSPACE
    scope_detail = _risk_resolution_detail(ctx.risk_resolution, invocation.arguments)
    if scope_detail is not None and not outside_workspace:
        detail = scope_detail if isinstance(detail, Text) and not detail.plain else Group(scope_detail, Text(), detail)

    # Same separator density as the tool-line grammar; the decision record
    # left in scrollback ("bash · … · accepted") is its sibling.
    # No "approval" prefix — the menu below already says a decision is
    # being asked for.
    sep = LABEL_SEP
    title: RenderableType | None = renderer.render_approval_title(ctx)
    # A generic head moves onto the docked frame's top border (D53); a custom
    # title (plan review) is its own surface and keeps its layout.
    generic_title = title is None and invocation.tool_name != EXIT_PLAN_MODE_TOOL
    if title is None:
        head = Text()
        head.append(display_tool_name(invocation.tool_name), style="approval.head")
        suffix = renderer.approval_title_suffix(ctx)
        if suffix:
            head.append(sep, style="muted")
            head.append(suffix, style="approval.head")
        title = head

    dangerous = _is_dangerous_safety_review(invocation.safety_review)
    # Body rails belong to the tool's detail layout, not the approval boundary.
    rule_style = "left_rule.danger" if dangerous else "left_rule.tool"
    if renderer.approval_detail_ruled:
        panel: RenderableType = block(title, detail, form="rule", rule_style=rule_style)
    else:
        panel = block(title, detail, form="bare")
    # Approval context is transient; only the reviewed content is committed
    # after an accepted write, without the workspace-boundary explanation.
    record_panel = (
        panel
        if scope_detail is None
        else block(
            title, record_detail, form="rule" if renderer.approval_detail_ruled else "bare", rule_style=rule_style
        )
    )
    if outside_workspace:
        scope_body = renderer.render_scope_approval_detail(ctx, rule_style=rule_style)
        if safety_line is not None:
            scope_body = Group(scope_body, Text(), safety_line)
        panel = _outside_workspace_panel(
            title,
            scope_body,
            resolved_target=scope_detail,
            write=invocation.tool_name in {"write_file", "update_file"},
        )
    # 顶线是区域边界（D31），独立走 margin=False，避免正文边距缩短它或留进决策记录。
    top_rule: RenderableType | None = None
    if not renderer.approval_detail_ruled or is_read_only_batch_tool(invocation.tool_name) or outside_workspace:
        top_rule = Rule(style=rule_style, characters=GLYPHS["section_rule"])
    # 面板是「值」：被测宽、capture 成 pt 头、打 scrollback、决策后重打。
    # marker 不预先烘进去——每个打印点用 print 的 marker 参数带上 ● 头。
    panel_bullet_style = renderer.approval_title_bullet_style(ctx)
    # In the full-screen host the docked frame is the boundary (D47), so the
    # rule stays out of the scrolling preview. Both are transient; only the
    # decision record enters the transcript. Legacy standalone menus still
    # capture the rule with the panel and fall back to scrollback when too
    # tall; non-tty output prints the complete panel.
    in_frame = get_console().transcript is not None
    frame_title: str | StyleAndTextTuples = messages.text("approval.frame.title")
    frame_title_fit: TitleFit = "lead"
    if in_frame and generic_title:
        frame_title = _frame_title_fragments(
            invocation.tool_name, renderer.approval_title_suffix(ctx), outside_workspace=outside_workspace
        )
        frame_title_fit = "tail"
        full_head = _outside_workspace_head(title) if outside_workspace else title
        framed_body = _framed_approval_body(
            renderer.render_framed_approval_detail(ctx, outside_workspace=outside_workspace),
            scope_detail=scope_detail,
            safety_line=safety_line,
            gap_after_scope=not outside_workspace or invocation.tool_name in {"write_file", "update_file"},
        )
        header = _framed_panel_header(framed_body, full_head=full_head, title_cells=_fragments_cells(frame_title))
    else:
        header = _approval_panel_header(panel, panel_bullet_style, top_rule=None if in_frame else top_rule)
    panel_in_scrollback = header is None
    panel_block_id = None
    if panel_in_scrollback:
        console = get_console()
        get_display().begin_screen()
        panel_block_id = _print_approval_panel(console, panel, panel_bullet_style, top_rule=top_rule)
        get_display().end_screen()

    # With the panel in the dynamic header the menu needs no title of its
    # own; only the scrollback-panel fallback keeps one to anchor the menu.
    menu_title = messages.text("approval.menu.title") if header is None else ""
    feedback = ""
    if _is_bash_approval_invocation(invocation):
        choice = await _request_bash_approval_choice(
            ui,
            invocation,
            header=header,
            menu_title=menu_title,
            frame_title=frame_title,
            frame_title_fit=frame_title_fit,
            danger=dangerous,
        )
    elif invocation.tool_name == EXIT_PLAN_MODE_TOOL:
        choice, feedback = await _request_exit_plan_approval_choice(
            ui,
            invocation,
            header=header,
            menu_title=menu_title,
            frame_title=messages.text("approval.frame.plan"),
            danger=dangerous,
        )
        if choice == "approve_auto_edits":
            # The restored status row carries the new mode, so the switch
            # needs no transcript notice, only the blank before the record.
            ui._switch_approval_mode_to_auto_edits()
            ui.print_blank()
            choice = "approve"
    else:
        choice = await ui._select_prompt(
            menu_title,
            [
                ("approve", _menu_row("approve")),
                ("cancel_to_human", _menu_row("cancel")),
            ],
            default_index=1 if dangerous else 0,
            header=header,
            presentation="auto" if invocation.tool_name in {"write_file", "update_file"} else "docked",
            frame_title=frame_title,
            frame_title_fit=frame_title_fit,
            danger=dangerous,
        )
        choice = choice or "cancel_to_human"

    _print_approval_decision(
        invocation,
        record_panel,
        panel_bullet_style=panel_bullet_style,
        approved=choice == "approve",
        revising=choice == "feedback",
        panel_in_scrollback=panel_in_scrollback,
        panel_block_id=panel_block_id,
    )

    if choice == "approve":
        suppress_next_write_result_detail(invocation.tool_name, invocation.arguments)
        return ToolApprovalResult(approved=True, continue_batch=True, continue_graph=True)
    if choice == "cancel_to_human":
        ui._turn_outcome = "canceled"
        return ToolApprovalResult(
            approved=False,
            reason=BASH_APPROVAL_CANCEL_REASON,
            continue_batch=False,
            continue_graph=True,
        )
    if choice == "feedback":
        # Collected inside the exit-plan menu loop (never empty here): an
        # empty prompt returns to the menu instead of denying blind.
        return ToolApprovalResult(
            approved=False,
            feedback=feedback,
            continue_batch=False,
            continue_graph=True,
        )
    ui._turn_outcome = "canceled"
    return ToolApprovalResult(approved=False, continue_batch=False, continue_graph=False)


async def _request_bash_approval_choice(
    ui,
    invocation: ToolInvocation,
    *,
    header: AnyFormattedText | None = None,
    menu_title: str = "",
    frame_title: str | StyleAndTextTuples | None = None,
    frame_title_fit: TitleFit = "lead",
    danger: bool = False,
) -> str:
    choices = [("approve", _menu_row("accept"))]
    if ui.remember_bash_prefix_callback is not None:
        try:
            pattern = derive_bash_approval_pattern(invocation.arguments)
            label = _format_bash_approval_prefix_label(pattern)
            # 这里的 … 是「前缀通配、后接任意参数」的示意，不是截断标记；
            # 与截断共用 ELLIPSIS token 是一处已按不变量 8 复核过的耦合：
            # 同一字形两个用途，判定保留。
            hint = messages.text("approval.menu.remember.hint", pattern=label, ellipsis=ELLIPSIS)
            choices.append(("remember", ChoiceLabel(messages.text("approval.menu.remember.label"), hint)))
        except ValueError:
            pass
    choices.append(("cancel_to_human", _menu_row("cancel")))
    # A dangerous safety-review verdict defaults the selection to cancel so
    # a reflexive Enter never runs the flagged command.
    default_index = len(choices) - 1 if _is_dangerous_safety_review(invocation.safety_review) else 0

    while True:
        choice = await ui._select_prompt(
            menu_title,
            choices,
            default_index=default_index,
            header=header,
            presentation="auto",
            frame_title=frame_title,
            frame_title_fit=frame_title_fit,
            danger=danger,
        )
        if choice != "remember":
            return choice or "cancel_to_human"
        try:
            saved = ui.remember_bash_prefix_callback(invocation)
            if inspect.isawaitable(saved):
                saved = await saved
        except Exception as exc:
            ui.print_error(str(exc))
            continue
        prefix = _format_bash_approval_prefix_label(str(saved))
        ui.print_info(messages.text("approval.remembered_prefix", prefix=prefix))
        ui.print_blank()
        return "approve"


async def _request_exit_plan_approval_choice(
    ui,
    invocation: ToolInvocation,
    *,
    header: AnyFormattedText | None = None,
    menu_title: str = "",
    frame_title: str | None = None,
    danger: bool = False,
) -> tuple[str, str]:
    # Plan review is this tool's approval. "approve + auto-edits" closes
    # the plan-approval/tool-approval gap: the user just reviewed the whole
    # plan, so per-edit approvals during execution are usually noise.
    # Feedback is collected inside the loop so an empty/canceled prompt
    # returns to the menu instead of denying with nothing actionable.
    while True:
        choice = (
            await ui._select_prompt(
                menu_title,
                [
                    ("approve", _menu_row("plan.approve")),
                    ("approve_auto_edits", _menu_row("plan.auto_edits")),
                    ("feedback", _menu_row("plan.revise")),
                    ("cancel_to_human", _menu_row("plan.cancel")),
                ],
                default_index=0,
                header=header,
                presentation="fullscreen",
                frame_title=frame_title,
                danger=danger,
            )
            or "cancel_to_human"
        )
        if choice != "feedback":
            return choice, ""
        try:
            hint = LABEL_SEP.join(
                messages.hint(f"approval.feedback.hint.{name}") for name in ("newline", "submit", "back")
            )
            feedback = (await ui.read_prompt(f"{messages.text('approval.feedback.prompt')} ", hint=hint)).strip()
        except (EOFError, KeyboardInterrupt):
            feedback = ""
        if feedback:
            return "feedback", feedback
        ui.print_info(messages.text("approval.feedback.empty"))


def _is_bash_approval_invocation(invocation: ToolInvocation) -> bool:
    if invocation.tool_name not in {"bash", "shell"}:
        return False
    command = invocation.arguments.get("command")
    return isinstance(command, str) and bool(command.strip())


def _print_approval_panel(
    console: AustereConsole,
    panel: RenderableType,
    bullet_style: str | None,
    *,
    top_rule: RenderableType | None = None,
) -> int | None:
    """Print the approval panel with its ● title bullet in the margin gutter.

    `top_rule` prints ahead of the panel at `margin=False` — it is the live
    region's boundary and spans the whole row (D31), unlike the panel body,
    which keeps the transcript margin.
    """
    if top_rule is not None:
        console.print(top_rule, margin=False)
    if bullet_style is not None:
        return console.print(panel, marker=GLYPHS["response_prefix"], marker_style=bullet_style)
    return console.print(panel)


def _approval_panel_header(
    panel: RenderableType,
    bullet_style: str | None,
    *,
    top_rule: RenderableType | None = None,
) -> AnyFormattedText | None:
    """Render the approval panel for the dynamic select region.

    Returns None when there is no dynamic region (non-tty) or the panel does
    not fit the viewport together with the menu — callers print it to
    scrollback then. Both readings live in `capture_menu_header`; only the
    panel's own print grammar (● marker, top rule) is this module's.
    """
    return capture_menu_header(lambda console: _print_approval_panel(console, panel, bullet_style, top_rule=top_rule))


def _print_approval_decision(
    invocation: ToolInvocation,
    panel: RenderableType,
    *,
    panel_bullet_style: str | None,
    approved: bool,
    panel_in_scrollback: bool,
    panel_block_id: int | None = None,
    revising: bool = False,
) -> None:
    """Commit the durable trace of the approval to scrollback.

    The interaction itself (panel + menu) is transient; what the transcript
    keeps is the call block — held since TOOL_CALL_STARTED — with the decision
    on its head line, and for write tools accepted off a transient panel, the
    reviewed change detail, since the post-approval result line only reports
    ok.

    `revising` (exit_plan_mode feedback) is not a real cancel: the agent will
    rewrite the plan and resubmit, so the held call block is dropped with no
    `… · canceled` trace between the two attempts.
    """
    if revising:
        # The TOOL_DENIED event that follows would only repeat this record.
        suppress_next_denied_trace(invocation.tool_name, invocation.arguments)
        discard_deferred_tool_call()
        return
    # A plain approval is silent (the call block is the record; a write's diff
    # commits with it). Only a denial ("canceled") or a safety verdict the
    # human overrode is loud enough to note. The record itself is shared with
    # replay, which rebuilds it from the call's outcome events (D51).
    review = invocation.safety_review
    verdict: str | None = None
    if review is not None:
        if review.unavailable:
            verdict = "unavailable"
        elif review.verdict in (SafetyVerdict.DANGEROUS, SafetyVerdict.UNCERTAIN):
            verdict = review.verdict.value

    ctx = ToolRenderContext(
        name=invocation.tool_name,
        arguments=invocation.arguments,
        tool_call_id=invocation.tool_call_id,
        run_id=invocation.run_id,
    )
    if approved and panel_in_scrollback:
        remember_reviewed_write(ctx, panel_block_id)

    def print_reviewed_panel() -> None:
        block_id = print_tool_renderable(panel, bullet_style=panel_bullet_style)
        remember_reviewed_write(ctx, block_id)

    apply_approval_decision(
        invocation.tool_name,
        invocation.arguments,
        approved=approved,
        verdict=verdict,
        tool_call_id=invocation.tool_call_id,
        run_id=invocation.run_id,
        print_record_detail=None if panel_in_scrollback else print_reviewed_panel,
    )


def _menu_row(name: str) -> ChoiceLabel:
    """动作与说明分开传入，选中时只突出动作，不改变说明的字重。"""
    label = messages.text(f"approval.menu.{name}.label")
    # hint 走 `messages.hint`：plan 的 revise 一条提到 Ctrl+J，键位名只有
    # `keys.py` 一个来源（D22）。其余条目没有键位占位符，注入对它们是空操作。
    hint = messages.hint(f"approval.menu.{name}.hint")
    return ChoiceLabel(label, hint)


def _frame_title_fragments(tool_name: str, suffix: str, *, outside_workspace: bool) -> StyleAndTextTuples:
    """The approval head as the docked frame's top-border title (D53): the tool
    name reads bright, its target and scope quiet."""
    parts = [suffix, messages.text("approval.scope.outside_workspace") if outside_workspace else ""]
    fragments: StyleAndTextTuples = [("class:frame.title", display_tool_name(tool_name))]
    detail = "".join(LABEL_SEP + part for part in parts if part)
    if detail:
        fragments.append(("class:frame.title.detail", detail))
    return fragments


def _fragments_cells(title: str | StyleAndTextTuples) -> int:
    if isinstance(title, str):
        return cell_len(title)
    return sum(cell_len(text) for _style, text, *_rest in title)


def _framed_approval_body(
    detail: RenderableType,
    *,
    scope_detail: Text | None,
    safety_line: Text | None,
    gap_after_scope: bool,
) -> RenderableType | None:
    """The body under a docked frame whose top border carries the head: no head
    line and no rail — the frame is the boundary (D53)."""
    parts: list[RenderableType] = []
    if scope_detail is not None:
        parts.append(scope_detail)
    if not (isinstance(detail, Text) and not detail.plain):
        if parts and gap_after_scope:
            parts.append(Text())
        parts.append(detail)
    if safety_line is not None:
        if parts:
            parts.append(Text())
        parts.append(safety_line)
    return Group(*parts) if parts else None


def _framed_panel_header(
    body: RenderableType | None, *, full_head: RenderableType, title_cells: int
) -> AnyFormattedText | None:
    """Capture the framed body; when the top border cannot hold the whole title
    at the width actually given, the full head opens the body instead, so the
    target is never only seen truncated. The check is conservative (the `box`
    and `title` frame modes differ by a few cells) — a near-fit costs one
    redundant head line, never a hidden path.

    Whatever the body shows keeps one blank row below the titled top border
    (D54); an empty body stays empty rather than a lone blank row."""

    def render(console: AustereConsole) -> None:
        overflow = title_cells > console.width - FRAME_INSET
        if body is None and not overflow:
            return
        console.print(Text())
        if overflow:
            console.print(full_head)
            if body is not None:
                console.print(Text())
        if body is not None:
            console.print(body)

    return capture_menu_header(render)


def _outside_workspace_head(title: RenderableType) -> RenderableType:
    suffix = Text(LABEL_SEP + messages.text("approval.scope.outside_workspace"), style="muted")
    return Text.assemble(title, suffix) if isinstance(title, Text) else Group(title, suffix)


def _outside_workspace_panel(
    title: RenderableType,
    detail: RenderableType,
    *,
    resolved_target: Text | None,
    write: bool,
) -> RenderableType:
    head = _outside_workspace_head(title)
    if resolved_target is not None:
        head = Group(head, resolved_target)
    if isinstance(detail, Text) and not detail.plain:
        return block(head)
    return block(head, detail, form="bare") if write else block(Group(head, detail))


def _risk_resolution_detail(resolution: RiskResolution | None, arguments: dict[str, Any]) -> Text | None:
    if resolution is None or resolution.reason is None:
        return None
    if resolution.reason == RiskReason.OUTSIDE_WORKSPACE:
        line = Text()
    elif resolution.reason == RiskReason.GIT_METADATA:
        line = Text.assemble(
            (GLYPHS["warning"], "warning"), " ", (messages.text("approval.scope.git_metadata"), "body")
        )
    else:
        return None
    requested = arguments.get("file_path") or arguments.get("repo_path") or arguments.get("path")
    if resolution.target and not _same_target(requested, resolution.target):
        if line.plain:
            line.append("\n")
        line.append(messages.text("approval.scope.resolved_target", target=resolution.target), style="muted")
    return line if line.plain else None


def _same_target(requested: object, target: str) -> bool:
    """Whether the resolved target only restates the requested path: the same
    location once made absolute against the first workspace root, or reached
    through a system-level alias alone (macOS `/tmp` → `/private/tmp`, D53).
    Any other symlink hop still shows the resolved target."""
    if not isinstance(requested, str) or not requested:
        return False
    if requested == target:
        return True
    absolute = absolute_display_path(requested)
    if absolute == target:
        return True
    for alias, real in _SYSTEM_PATH_ALIASES:
        if absolute == alias or absolute.startswith(alias + "/"):
            return real + absolute[len(alias) :] == target
    return False


def _is_dangerous_safety_review(review: SafetyReviewResult | None) -> bool:
    return review is not None and review.verdict == SafetyVerdict.DANGEROUS


def _safety_review_line(review: SafetyReviewResult | None) -> Text | None:
    if review is None:
        return None
    line = Text()
    if review.unavailable:
        line.append(messages.text("approval.safety.unavailable"), style="muted")
        if review.unavailable_reason:
            line.append(f" — {review.unavailable_reason}", style="muted")
        return line
    truncated = messages.text("approval.safety.truncated_command")
    truncated_suffix = f"{LABEL_SEP}{truncated}" if review.truncated else ""
    label = messages.text("approval.safety.label")
    if review.verdict == SafetyVerdict.DANGEROUS:
        style = "danger"
        verdict = messages.text("approval.safety.verdict.dangerous_upper")
    elif review.verdict == SafetyVerdict.UNCERTAIN:
        style = "warning"
        verdict = messages.text("approval.safety.verdict.uncertain")
    else:
        return None
    line.append(f"{label}{LABEL_SEP}", style="muted")
    line.append(verdict, style=style)
    line.append(truncated_suffix, style="muted")
    if review.reason:
        line.append(f" — {review.reason}", style="body")
    if review.categories:
        line.append("\n")
        categories = messages.text("approval.safety.categories_label")
        line.append(f"{categories}{LABEL_SEP}", style="muted")
        line.append(", ".join(review.categories), style="body")
    if review.evidence:
        line.append("\n")
        line.append(f"{messages.text('approval.safety.evidence_label')}{LABEL_SEP}", style="muted")
        line.append(review.evidence, style="body")
    return line


def _format_bash_approval_prefix_label(pattern: str) -> str:
    pattern = " ".join(pattern.strip().split())
    if pattern.endswith(" *"):
        return pattern[:-2].strip()
    return pattern
