"""Tool approval flow — Rich panel + prompt_toolkit select prompt."""

from __future__ import annotations

from rich.panel import Panel
from rich.text import Text

from austere.core.tools.approval import ToolApprovalResult
from austere.core.tools.invocation import ToolInvocation
from austere.tui.console import get_console
from austere.tui.display import get_display
from austere.tui.prompt import read_prompt_v2, select_prompt_v2
from austere.tui.state import is_approval_auto_v2
from austere.tui.tool_renderers import ToolRenderContext, get_renderer


async def on_tool_approval_v2(invocation: ToolInvocation) -> ToolApprovalResult:
    if is_approval_auto_v2():
        return ToolApprovalResult(approved=True, continue_batch=True, continue_graph=True)

    get_display().hide()

    ctx = ToolRenderContext(name=invocation.tool_name, arguments=invocation.arguments)
    renderer = get_renderer(invocation.tool_name)
    detail = renderer.render_approval_detail(ctx)

    title = Text()
    title.append("approval required", style="approval.title")
    title.append("  ·  ", style="muted")
    title.append(invocation.tool_name, style="approval.title")
    suffix = renderer.approval_title_suffix(ctx)
    if suffix:
        title.append("  ·  ", style="muted")
        title.append(suffix, style="approval.title")

    panel = Panel(
        detail,
        title=title,
        title_align="left",
        border_style="approval.border",
        padding=(1, 3),
    )
    console = get_console()
    console.print()
    console.print(panel)
    console.print()

    choice = await select_prompt_v2(
        "select an action",
        [
            ("approve", "approve · execute the tool"),
            ("deny", "deny · cancel this call"),
            ("feedback", "deny + feedback · let the agent retry"),
        ],
    )

    if choice == "approve":
        return ToolApprovalResult(approved=True, continue_batch=True, continue_graph=True)
    if choice == "feedback":
        try:
            feedback = (await read_prompt_v2("feedback ")).strip()
        except (EOFError, KeyboardInterrupt):
            feedback = ""
        return ToolApprovalResult(
            approved=False,
            feedback=feedback,
            continue_batch=False,
            continue_graph=True,
        )
    return ToolApprovalResult(approved=False, continue_batch=False, continue_graph=False)
