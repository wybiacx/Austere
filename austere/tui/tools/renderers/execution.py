"""execution 域：bash/shell 合并块与后台伴生工具（output/kill）。"""

from __future__ import annotations

from rich.console import Group, RenderableType
from rich.constrain import Constrain
from rich.padding import Padding
from rich.syntax import Syntax
from rich.text import Text

from austere.app.output_details import ToolOutputReference
from austere.tui import messages
from austere.tui.blocks import ClampedCommand, ClampedOutput, branch_row, result_block
from austere.tui.blocks.clamp import COMMAND_MAX_WIDTH
from austere.tui.blocks.execution_details import ExecutionDetails
from austere.tui.layout import LABEL_SEP, format_duration
from austere.tui.theme import GLYPHS, PALETTE, syntax_theme
from austere.tui.tools.base import ToolRenderContext, ToolRenderer, strip_exit_code, tool_head
from austere.tui.tools.registry import register

# Execution (bash/shell) merged-block output preview. Kept short so a long run's
# transcript stays scannable; the shared _RESULT_PREVIEW_LINES governs other
# tools' previews and is deliberately left untouched.
_EXEC_RESULT_PREVIEW_LINES = 4


class RunBashRenderer(ToolRenderer):
    name = "run_bash"
    approval_detail_ruled = False
    result_supersedes_call = True
    merged_execution = True
    syntax_lang = "bash"
    ansi_output = True
    output_max_width = COMMAND_MAX_WIDTH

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
            head.append(LABEL_SEP, style="muted")
            head.append(suffix, style="label.tool")
        return head

    def execution_command_body(self, ctx: ToolRenderContext) -> RenderableType:
        # Plain text, not syntax-highlighted: the executed command reads as one
        # string in the transcript and live tail (only the approval panel
        # highlights it). Long commands clamp to two lines with a trailing ….
        return ClampedCommand(str(ctx.arguments.get("command", "")), max_lines=self.live_context_max_lines)

    def execution_ok(self, ctx: ToolRenderContext) -> bool:
        """Whether the call reads as a success: the tool ran AND the command
        exited 0.

        The single source of truth for everything the outcome drives — the head's
        status word, the ● bullet, the rule colour, and which end of the output
        the preview folds away. Callers that need only the verdict use this
        instead of building a head they throw away.
        """
        exit_code, _ = strip_exit_code(ctx.result_text)
        return ctx.status == "ok" and (exit_code is None or exit_code == 0)

    def execution_result_head(
        self,
        ctx: ToolRenderContext,
        *,
        note: Text | None = None,
        duration_ms: int | None = None,
    ) -> tuple[Text, bool]:
        """Merged-block head: `Bash · <suffix> [· note] [· status] · exit N [· duration]`.

        The status word only shows on failure (danger, never swallowed); a
        clean run stays silent of it like the rest of the transcript.
        """
        exit_code, _ = strip_exit_code(ctx.result_text)
        ok = self.execution_ok(ctx)
        head = self.execution_call_head(ctx)
        sep = LABEL_SEP
        if note is not None and note.plain:
            head.append(sep, style="muted")
            head.append_text(note)
        if not ok:
            status = ctx.status if ctx.status not in ("", "ok") else "error"
            head.append(sep, style="muted")
            head.append(status, style="danger")
        if exit_code is not None:
            head.append(sep, style="muted")
            head.append(messages.text("tools.result.exit_code", code=exit_code), style="muted")
        # A background invocation measures startup, not the command's lifetime.
        if duration_ms is not None and not ctx.arguments.get("run_in_background"):
            head.append(sep, style="muted")
            head.append(format_duration(duration_ms), style="muted")
        return head, ok

    def render_approval_detail(self, ctx):
        command = ctx.arguments.get("command")
        if not isinstance(command, str) or command == "":
            return Text.assemble(
                (GLYPHS["warning"], "danger"), " ", (messages.text("tools.execution.missing_command"), "body")
            )

        # 无左竖条的命令用与 markdown 围栏代码块同款的底色块提供边界感。
        return Syntax(
            command,
            self.syntax_lang,
            theme=syntax_theme(),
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
            key = "tools.execution.in_sandbox" if ctx.execution_sandboxed else "tools.execution.out_of_sandbox"
            parts.append(messages.text(key))
        return LABEL_SEP.join(parts)

    def render_details(self, ctx, *, note=None, duration_ms=None):
        head, _ = self.execution_result_head(ctx, note=note, duration_ms=duration_ms)
        _, body = strip_exit_code(ctx.result_text)
        persisted = ctx.output.get("persisted")
        uri = persisted.get("uri", "") if isinstance(persisted, dict) else ""
        reference = ToolOutputReference(ctx.run_id, uri) if uri else None
        return ExecutionDetails(
            head,
            str(ctx.arguments_for_display.get("command", "")),
            body or "",
            reference,
            reference_exit_code=True,
            ansi_output=self.ansi_output,
            output_max_width=self.output_max_width,
        )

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
        first lines, a failure keeps its last ones (see `ClampedOutput`), so a
        failed block always shows the diagnosis instead of a banner. The body
        itself stays `body`-colored either way (D28) — the head's exit code and
        the `left_rule.danger` rail carry the failure.
        """
        head, ok = self.execution_result_head(ctx, note=note, duration_ms=duration_ms)
        _, body_text = strip_exit_code(ctx.result_text)
        glyph_style = "left_rule.tool" if ok else "left_rule.danger"
        rows: list[RenderableType] = [head, Padding(self.execution_command_body(ctx), (0, 0, 0, 2))]
        if any(line.strip() for line in (body_text or "").splitlines()):
            body = ClampedOutput(
                body_text,
                max_lines=_EXEC_RESULT_PREVIEW_LINES,
                tail=not ok,
                ansi_output=self.ansi_output,
            )
            rows.append(branch_row(Constrain(body, self.output_max_width), rule_style=glyph_style))
        return Group(*rows)


class BashAliasRenderer(RunBashRenderer):
    name = "bash"


class ShellRenderer(RunBashRenderer):
    name = "shell"
    syntax_lang = "powershell"


class BackgroundTaskCompanionRenderer(ToolRenderer):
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
        return tool_head(self.name, self._task_id(ctx))

    def render_details(self, ctx, *, note=None, duration_ms=None):
        persisted = ctx.output.get("persisted")
        uri = persisted.get("uri", "") if isinstance(persisted, dict) else ""
        reference = ToolOutputReference(ctx.run_id, uri) if uri else None
        prefix = ""
        background_status = ctx.output.get("background_status")
        if (
            reference is not None
            and ctx.name in {"bash_output", "shell_output"}
            and isinstance(background_status, str)
            and background_status
        ):
            prefix = messages.text("transcript.details.background_prefix", status=background_status)
        return ExecutionDetails(
            tool_head(ctx.name, self._task_id(ctx)),
            "",
            ctx.result_text,
            reference,
            reference_prefix=prefix,
            ansi_output=self.ansi_output,
        )

    def render_result(self, ctx):
        status = ctx.status if ctx.status not in ("", "ok") else "ok"
        kind = "ok" if status == "ok" else "error"
        # Keep it short like the execution tail, but from the HEAD: background
        # task output leads with a `status:` line that must stay visible.
        return result_block(
            ctx.name,
            status,
            ctx.result_text,
            extra=self._task_id(ctx),
            kind=kind,
            branch=True,
            max_lines=_EXEC_RESULT_PREVIEW_LINES,
            ansi_output=self.ansi_output,
        )


class BashOutputRenderer(BackgroundTaskCompanionRenderer):
    name = "bash_output"
    ansi_output = True


class ShellOutputRenderer(BackgroundTaskCompanionRenderer):
    name = "shell_output"
    ansi_output = True


class BashKillRenderer(BackgroundTaskCompanionRenderer):
    name = "bash_kill"


class ShellKillRenderer(BackgroundTaskCompanionRenderer):
    name = "shell_kill"


register(RunBashRenderer())
register(BashAliasRenderer())
register(ShellRenderer())
register(BashOutputRenderer())
register(ShellOutputRenderer())
register(BashKillRenderer())
register(ShellKillRenderer())
