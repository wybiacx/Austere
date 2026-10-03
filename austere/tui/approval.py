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

from prompt_toolkit.formatted_text import AnyFormattedText
from rich.console import Group, RenderableType
from rich.rule import Rule
from rich.text import Text

from austere.core.tools.contracts.approval import ToolApprovalResult
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.provider import RiskReason, RiskResolution
from austere.core.tools.contracts.safety import SafetyReviewResult, SafetyVerdict
from austere.core.tools.implementations.plan_mode import EXIT_PLAN_MODE_TOOL
from austere.core.tools.implementations.shell.bash_prefix_approval import (
    BASH_APPROVAL_CANCEL_REASON,
    derive_bash_approval_pattern,
)
from austere.tui import messages
from austere.tui.blocks import block
from austere.tui.console import AustereConsole, get_console
from austere.tui.controls.select import ChoiceLabel
from austere.tui.display import get_display
from austere.tui.layout import ELLIPSIS, LABEL_SEP, display_tool_name
from austere.tui.menu_header import capture_menu_header
from austere.tui.stream import (
    discard_deferred_tool_call,
    flush_deferred_tool_call,
    hold_deferred_call_note,
    hold_execution_call,
    is_read_only_batch_tool,
    print_tool_renderable,
    record_read_only_approval,
    suppress_next_denied_trace,
    suppress_next_write_result_detail,
)
from austere.tui.stream.retained import take_retained_tool
from austere.tui.theme import GLYPHS
from austere.tui.tools import ToolRenderContext, get_renderer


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
    # The full-screen host keeps the boundary outside the scrolling preview.
    # Both are transient; only the decision record enters the transcript.
    # Legacy standalone menus still capture them together and fall back to
    # scrollback when too tall; non-tty output prints the complete panel.
    fixed_header = None
    if top_rule is not None and get_console().transcript is not None:
        fixed_header = capture_menu_header(lambda console: console.print(top_rule, margin=False))
    header = _approval_panel_header(panel, panel_bullet_style, top_rule=None if fixed_header is not None else top_rule)
    panel_in_scrollback = header is None
    if panel_in_scrollback:
        console = get_console()
        get_display().begin_screen()
        _print_approval_panel(console, panel, panel_bullet_style, top_rule=top_rule)
        get_display().end_screen()

    # With the panel in the dynamic header the menu needs no title of its
    # own; only the scrollback-panel fallback keeps one to anchor the menu.
    menu_title = messages.text("approval.menu.title") if header is None else ""
    feedback = ""
    if _is_bash_approval_invocation(invocation):
        choice = await _request_bash_approval_choice(
            ui, invocation, header=header, fixed_header=fixed_header, menu_title=menu_title
        )
    elif invocation.tool_name == EXIT_PLAN_MODE_TOOL:
        choice, feedback = await _request_exit_plan_approval_choice(
            ui, invocation, header=header, fixed_header=fixed_header, menu_title=menu_title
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
            fixed_header=fixed_header,
            presentation="auto" if invocation.tool_name in {"write_file", "update_file"} else "docked",
        )
        choice = choice or "cancel_to_human"

    _print_approval_decision(
        invocation,
        record_panel,
        panel_bullet_style=panel_bullet_style,
        approved=choice == "approve",
        revising=choice == "feedback",
        panel_in_scrollback=panel_in_scrollback,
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
    fixed_header: AnyFormattedText | None = None,
    menu_title: str = "",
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
            fixed_header=fixed_header,
            presentation="auto",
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
    fixed_header: AnyFormattedText | None = None,
    menu_title: str = "",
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
                fixed_header=fixed_header,
                presentation="fullscreen",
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


# Tools whose post-approval ok line suppresses the change detail because "the
# approval panel already showed it". With a transient panel that trace would
# vanish, so the reviewed panel is committed to scrollback on accept instead.
_APPROVAL_RECORD_DETAIL_TOOLS = frozenset({"write_file", "update_file", EXIT_PLAN_MODE_TOOL})


def _print_approval_panel(
    console: AustereConsole,
    panel: RenderableType,
    bullet_style: str | None,
    *,
    top_rule: RenderableType | None = None,
) -> None:
    """Print the approval panel with its ● title bullet in the margin gutter.

    `top_rule` prints ahead of the panel at `margin=False` — it is the live
    region's boundary and spans the whole row (D31), unlike the panel body,
    which keeps the transcript margin.
    """
    if top_rule is not None:
        console.print(top_rule, margin=False)
    if bullet_style is not None:
        console.print(panel, marker=GLYPHS["response_prefix"], marker_style=bullet_style)
    else:
        console.print(panel)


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
    sep = LABEL_SEP
    if not approved:
        # The TOOL_DENIED event that follows would only repeat this record.
        suppress_next_denied_trace(invocation.tool_name, invocation.arguments)
    if revising:
        discard_deferred_tool_call()
        return
    # A plain approval is silent (the call block is the record; a write's diff
    # commits below). Only a denial ("canceled") or a safety verdict the human
    # overrode is loud enough to note.
    note = Text()
    if not approved:
        note.append(messages.text("approval.note.canceled"), style="warning")
    review = invocation.safety_review
    verdict: tuple[str, str] | None = None
    if review is not None:
        if review.unavailable:
            verdict = (messages.text("approval.safety.unavailable"), "muted")
        elif review.verdict == SafetyVerdict.DANGEROUS:
            verdict = (messages.text("approval.safety.verdict.dangerous"), "danger")
        elif review.verdict == SafetyVerdict.UNCERTAIN:
            verdict = (messages.text("approval.safety.verdict.uncertain"), "warning")
    if verdict is not None:
        if note.plain:
            note.append(sep, style="muted")
        note.append(verdict[0], style=verdict[1])
    if approved and invocation.tool_name in _APPROVAL_RECORD_DETAIL_TOOLS and hold_deferred_call_note(note):
        # Fast write tools: keep the block held so the completion handler prints
        # one merged line (bare call head, no "accepted" ceremony) instead of
        # two near-identical neighbors. The reviewed detail commits now.
        if not panel_in_scrollback:
            print_tool_renderable(panel, bullet_style=panel_bullet_style)
        return
    if record_read_only_approval(
        ToolRenderContext(
            name=invocation.tool_name,
            arguments=invocation.arguments,
            status="denied" if not approved else "",
        ),
        approved=approved,
        note=note,
    ):
        return
    if approved and hold_execution_call(note):
        # Merged-execution tools (bash/shell): the approval panel is already
        # the reviewed record; the command stays in the live toolbar while it
        # runs and the completion prints one merged block with the decision
        # note folded into its head.
        return
    renderer = get_renderer(invocation.tool_name)
    # suppress_call tools (web_search/web_fetch) never print a generic
    # "approval · <tool>" line: a plain approval is SILENT (the result block
    # below is the whole record), and a cancel commits the tool's OWN head
    # (WebSearch · "query") led by a red ● — the same block shape as a result,
    # not an approval-flavored line. Only a surfaced safety verdict falls back
    # to the standalone line. Other tools keep their degenerate-fallback record.
    if renderer.suppress_call and verdict is None:
        if not approved:
            # The tool's own head (WebSearch · "query"), led by a red ● and
            # tagged "canceled" — the query rides the approval title suffix, so
            # no misleading result count (nothing ran).
            ctx = ToolRenderContext(
                name=invocation.tool_name,
                arguments=invocation.arguments,
                tool_call_id=invocation.tool_call_id,
                run_id=invocation.run_id,
            )
            head = Text()
            head.append(display_tool_name(invocation.tool_name), style="label.tool")
            suffix = renderer.approval_title_suffix(ctx)
            if suffix:
                head.append(sep, style="muted")
                head.append(suffix, style="label.tool")
            head.append(sep, style="muted")
            head.append(messages.text("approval.note.canceled"), style="warning")
            print_tool_renderable(head, bullet_style="danger", block_id=take_retained_tool(ctx))
        return
    silent_approve = approved and not note.plain and renderer.suppress_call
    # A canceled deferred flush leads with a red ● (the "canceled" note rides
    # the head), matching the cancel bullet on the suppress_call and standalone
    # records below.
    flush_bullet = "danger" if not approved else None
    if not flush_deferred_tool_call(note, bullet_style=flush_bullet) and not silent_approve:
        # Standalone decision record (approval requested outside the event flow):
        # a cancel is a compact record led by a red ● (the bullet says
        # "canceled", so the word is dropped); a safety verdict rides the line.
        line = Text()
        line.append("approval", style="label.tool")
        line.append(sep, style="muted")
        line.append(display_tool_name(invocation.tool_name), style="label.tool")
        bullet_style: str | None = None
        if not approved:
            bullet_style = "danger"
            if verdict is not None:
                line.append(sep, style="muted")
                line.append(verdict[0], style=verdict[1])
        elif note.plain:
            line.append(sep, style="muted")
            line.append_text(note)
        print_tool_renderable(line, bullet_style=bullet_style)
    if approved and not panel_in_scrollback and invocation.tool_name in _APPROVAL_RECORD_DETAIL_TOOLS:
        print_tool_renderable(panel, bullet_style=panel_bullet_style)


def _menu_row(name: str) -> ChoiceLabel:
    """动作与说明分开传入，选中时只突出动作，不改变说明的字重。"""
    label = messages.text(f"approval.menu.{name}.label")
    # hint 走 `messages.hint`：plan 的 revise 一条提到 Ctrl+J，键位名只有
    # `keys.py` 一个来源（D22）。其余条目没有键位占位符，注入对它们是空操作。
    hint = messages.hint(f"approval.menu.{name}.hint")
    return ChoiceLabel(label, hint)


def _outside_workspace_panel(
    title: RenderableType,
    detail: RenderableType,
    *,
    resolved_target: Text | None,
    write: bool,
) -> RenderableType:
    suffix = Text(LABEL_SEP + messages.text("approval.scope.outside_workspace"), style="muted")
    head = Text.assemble(title, suffix) if isinstance(title, Text) else Group(title, suffix)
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
    if resolution.target and resolution.target != requested:
        if line.plain:
            line.append("\n")
        line.append(messages.text("approval.scope.resolved_target", target=resolution.target), style="muted")
    return line if line.plain else None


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
