"""git 域：五个只读 git 工具，成功静默、失败走安全错误块。"""

from __future__ import annotations

from austere.tui.layout import LABEL_SEP
from austere.tui.tools.base import PathToolRenderer, safe_error_block, tool_head
from austere.tui.tools.registry import register


class GitToolRenderer(PathToolRenderer):
    path_argument = "repo_path"
    # Only the repository is a workspace path; `path` is relative to the repo.
    display_path_keys = ("repo_path",)
    quiet_result_on_ok = True

    def _repo_head(self, ctx, extra=""):
        repo = str(ctx.arguments_for_display.get("repo_path", "") or "")
        return tool_head(self.name, LABEL_SEP.join(part for part in (repo, extra) if part))

    def render_result(self, ctx):
        return safe_error_block(self.name, ctx) if ctx.status not in ("ok", "") else None


class GitStatusRenderer(GitToolRenderer):
    name = "git_status"

    def render_call(self, ctx):
        return self._repo_head(ctx)


class GitLogRenderer(GitToolRenderer):
    name = "git_log"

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
        return self._repo_head(ctx, extra)


class GitDiffRenderer(GitToolRenderer):
    name = "git_diff"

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
        return self._repo_head(ctx, extra)


class GitShowRenderer(GitToolRenderer):
    name = "git_show"

    def render_call(self, ctx):
        ref = str(ctx.arguments.get("ref", "HEAD"))
        extra = f"{ref} --stat" if ctx.arguments.get("stat") else ref
        return self._repo_head(ctx, extra)


class GitRefsRenderer(GitToolRenderer):
    name = "git_refs"

    def render_call(self, ctx):
        ref_type = str(ctx.arguments.get("ref_type", "all"))
        extra = "" if ref_type == "all" else ref_type
        return self._repo_head(ctx, extra)


register(GitStatusRenderer())
register(GitLogRenderer())
register(GitDiffRenderer())
register(GitShowRenderer())
register(GitRefsRenderer())
