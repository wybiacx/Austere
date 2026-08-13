"""git 域：五个只读 git 工具，成功静默、失败走安全错误块。"""

from __future__ import annotations

from austere.tui.tools.base import ToolRenderer, _safe_error_block, _tool_head
from austere.tui.tools.registry import register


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


register(GitStatusRenderer())
register(GitLogRenderer())
register(GitDiffRenderer())
register(GitShowRenderer())
register(GitRefsRenderer())
