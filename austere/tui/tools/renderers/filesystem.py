"""filesystem 域：read/find/list/grep/file_info/write/update 的块渲染。"""

from __future__ import annotations

from rich.console import Group
from rich.text import Text

from austere.tui.blocks import _capped_code, _guess_lang, _render_review_diff, _result_block
from austere.tui.layout import info_line, key_value_lines, left_ruled
from austere.tui.tools.base import ToolRenderer, _preview_value, _tool_head
from austere.tui.tools.registry import register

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


register(ReadFileRenderer())
register(FindFilesRenderer())
register(ListDirectoryRenderer())
register(GrepRenderer())
register(RgRenderer())
register(FileInfoRenderer())
register(WriteFileRenderer())
register(UpdateFileRenderer())
