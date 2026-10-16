"""filesystem 域：read/find/list/grep/file_info/write/update 的块渲染。"""

from __future__ import annotations

import re

from rich.text import Text

from austere.tui import messages
from austere.tui.blocks import block, capped_code, guess_lang, render_review_diff, result_block
from austere.tui.blocks.execution_details import ExecutionDetails
from austere.tui.layout import count_phrase, format_byte_size, info_line, key_value_lines
from austere.tui.theme import GLYPHS
from austere.tui.tools.base import PathToolRenderer, ToolRenderer, preview_value, tool_head
from austere.tui.tools.registry import register

# write_file result-block transcript caps. A write_file result is whole-file
# material (a full rewrite's diff or a new file's entire content), so it gets a
# capped preview — Ctrl+O loads the execution-time detail source; manual /
# DANGEROUS approvals also show the whole preview in their panel. Diff rows
# (context and gap rows included) get more room than a new file's full content,
# which is model-authored text with low information density. update_file is
# deliberately uncapped: its edits are small and targeted, and the diff is the
# user's view of the change.
_WRITE_RESULT_DIFF_LINES = 20
_WRITE_RESULT_CONTENT_LINES = 10


def _write_details(ctx):
    path = str(ctx.arguments_for_display.get("file_path", "?"))
    head = info_line(ctx.name, extra=path)
    if ctx.status != "ok":
        return ExecutionDetails(head, "", ctx.result_text)
    metadata = ctx.display_metadata.get("diff_output")
    metadata = metadata if isinstance(metadata, dict) else {}
    if ctx.display_diff or metadata:
        legacy_truncated = re.search(r"\n\.\.\. \[diff truncated to \d+ chars\]$", ctx.display_diff)
        return ExecutionDetails(
            head,
            "",
            ctx.display_diff[: legacy_truncated.start()] if legacy_truncated else ctx.display_diff,
            ctx.output_reference(metadata.get("persisted")),
            body_format="diff",
            language=guess_lang(path),
            truncated=bool(metadata.get("preview_truncated") or legacy_truncated),
            error=str(metadata.get("persist_error") or ""),
        )
    content = ctx.arguments.get("content")
    if ctx.name == "write_file" and isinstance(content, str):
        return ExecutionDetails(head, "", content, body_format="code", language=guess_lang(path))
    return None


class ReadFileRenderer(PathToolRenderer):
    name = "read_file"
    quiet_result_on_ok = True

    def render_call(self, ctx):
        path = str(ctx.arguments_for_display.get("file_path", "."))
        return tool_head(self.name, path)

    def render_scope_approval_detail(self, ctx, *, rule_style="left_rule.tool"):
        pairs = [
            (key, preview_value(value))
            for key, value in ctx.arguments_for_display.items()
            if key not in {self.path_argument, "offset", "limit"}
        ]
        return key_value_lines(pairs, key_style="approval.key", val_style="approval.value") if pairs else Text()

    def render_result(self, ctx):
        # Image reads break the quiet-on-ok rule with one info line: the call
        # block only names the path, and what the model actually received (an
        # image, its format/dimensions/weight) is invisible in the transcript
        # otherwise. display_metadata is persisted, so replay renders the same.
        image = ctx.display_metadata.get("image")
        ok = ctx.status == "ok" or ctx.status == ""
        if ok and isinstance(image, dict):
            path = str(ctx.arguments_for_display.get("file_path", ""))
            extra = messages.text("tools.filesystem.read.image", path=path, summary=image_summary(image))
            return info_line(self.name, extra=extra)
        return super().render_result(ctx)


def image_summary(image: dict) -> str:
    """What an image read handed the model: `image/png 1024x768, 2.0 MB`, or
    without dimensions when the reader could not tell them."""
    mime = str(image.get("mime_type", "") or "image")
    size = format_byte_size(int(image.get("size_bytes", 0) or 0))
    width, height = image.get("width"), image.get("height")
    if width and height:
        return messages.text("tools.filesystem.read.image_summary", mime=mime, width=width, height=height, size=size)
    return messages.text("tools.filesystem.read.image_summary_no_dims", mime=mime, size=size)


class FindFilesRenderer(PathToolRenderer):
    name = "find_files"
    path_argument = "path"
    display_path_keys = ("path",)
    quiet_result_on_ok = True

    def render_call(self, ctx):
        args = ctx.arguments_for_display
        path = str(args.get("path", "."))
        include = str(args.get("include", "*"))
        if include != "*":
            path = f"{path} ({include})"
        return tool_head(self.name, path)


class ListDirectoryRenderer(PathToolRenderer):
    name = "list_directory"
    path_argument = "path"
    display_path_keys = ("path",)
    quiet_result_on_ok = True

    def render_call(self, ctx):
        args = ctx.arguments_for_display
        path = str(args.get("path", "."))
        depth = args.get("depth", 1)
        if depth != 1:
            path = messages.text("tools.filesystem.list.depth", path=path, depth=depth)
        return tool_head(self.name, path)


class GrepRenderer(PathToolRenderer):
    name = "grep"
    path_argument = "path"
    display_path_keys = ("path",)
    quiet_result_on_ok = True
    # rg/grep 是装配期二选一的同用途工具,统一显示成 "Search"(见 _TOOL_DISPLAY_NAMES),
    # transcript 不再随机器上有没有 ripgrep 而变。

    def _format_args(self, arguments):
        pairs = [
            ("pattern", preview_value(arguments.get("pattern", ""))),
            ("path", str(arguments.get("path", "."))),
        ]
        return key_value_lines(pairs)


class RgRenderer(GrepRenderer):
    name = "rg"


class FileInfoRenderer(PathToolRenderer):
    name = "file_info"
    quiet_result_on_ok = True

    def render_call(self, ctx):
        return tool_head(self.name, str(ctx.arguments_for_display.get("file_path", ".")))


class WriteFileRenderer(ToolRenderer):
    name = "write_file"
    display_path_keys = ("file_path",)
    result_supersedes_call = True

    def render_call(self, ctx):
        path = str(ctx.arguments_for_display.get("file_path", "?"))
        return tool_head(self.name, path)

    def render_approval_detail(self, ctx):
        return self._render_approval_detail(ctx, form="bare")

    def render_scope_approval_detail(self, ctx, *, rule_style="left_rule.tool"):
        return self._render_approval_detail(ctx, form="rule_flush", rule_style=rule_style)

    def render_framed_approval_detail(self, ctx, *, outside_workspace):
        return self._render_approval_detail(ctx, form="flush")

    def _render_approval_detail(self, ctx, *, form, rule_style="left_rule.tool"):
        path = str(ctx.arguments_for_display.get("file_path", "?"))
        content = ctx.arguments.get("content")
        if not isinstance(content, str):
            return Text.assemble(
                (GLYPHS["warning"], "danger"), " ", (messages.text("tools.filesystem.write.missing_content"), "body")
            )

        preview = ctx.preview
        # Overwriting an existing file: show a line-numbered diff against the
        # current contents so the reviewer can catch an accidental clobber.
        if preview is not None and preview.tool == "write_file":
            if preview.kind == "error":
                unavailable = messages.text("tools.filesystem.write.preview_unavailable")
                return Text.assemble((GLYPHS["warning"], "danger"), " ", (preview.error or unavailable, "body"))
            if preview.kind == "overwrite":
                header = Text(messages.text("tools.filesystem.write.overwrite"), style="muted")
                if not preview.diff:
                    note = preview.error or messages.text("blocks.diff.no_textual_diff")
                    return block(header, Text(note, style="muted"), form="bare")
                return block(
                    header, render_review_diff(preview.diff, lang=guess_lang(path)), form=form, rule_style=rule_style
                )
            # kind == "create": fall through to the new-content preview below.

        header = Text(messages.text("tools.filesystem.write.new_file"), style="muted")
        return block(header, capped_code(content, guess_lang(path)), form=form, rule_style=rule_style)

    def approval_title_suffix(self, ctx):
        return str(ctx.arguments_for_display.get("file_path", "") or "")

    def render_details(self, ctx, *, note=None, duration_ms=None):
        return _write_details(ctx)

    def result_bullet_style(self, ctx):
        return "success" if ctx.status == "ok" else "danger"

    def render_result(self, ctx):
        path = str(ctx.arguments_for_display.get("file_path", "?"))
        if ctx.status != "ok":
            # Carry the path on failure too: an auto-approved write drops its call
            # block, so this error head is the only place the target file appears.
            return result_block("write_file", ctx.status, ctx.result_text, extra=path, kind="error")
        head = info_line("write_file", extra=path)
        # Overwriting an existing file: the completed event carries the execution
        # -time diff (result.display_diff), so show the compact diff instead of
        # the whole new file. A new file has no "before" (empty display_diff), so
        # it falls through to the content preview below.
        if ctx.display_diff:
            return block(
                head,
                render_review_diff(ctx.display_diff, cap=_WRITE_RESULT_DIFF_LINES, lang=guess_lang(path)),
                form="rule",
            )
        content = ctx.arguments.get("content")
        if not isinstance(content, str) or not content.strip():
            return head
        # This is the unreviewed path (auto-approved writes; also replay): a
        # capped preview keeps the transcript scannable — the full content is in
        # the journal and the file itself. After a human approval, events
        # suppression prints only the status line.
        return block(
            head,
            capped_code(content, guess_lang(path), cap=_WRITE_RESULT_CONTENT_LINES),
            form="rule",
        )


class UpdateFileRenderer(ToolRenderer):
    name = "update_file"
    display_path_keys = ("file_path",)
    result_supersedes_call = True

    def render_call(self, ctx):
        path = str(ctx.arguments_for_display.get("file_path", "?"))
        return tool_head(self.name, path)

    def render_approval_detail(self, ctx):
        return self._render_approval_detail(ctx, form="bare")

    def render_scope_approval_detail(self, ctx, *, rule_style="left_rule.tool"):
        return self._render_approval_detail(ctx, form="rule_flush", rule_style=rule_style)

    def render_framed_approval_detail(self, ctx, *, outside_workspace):
        return self._render_approval_detail(ctx, form="flush")

    def _render_approval_detail(self, ctx, *, form, rule_style="left_rule.tool"):
        path = str(ctx.arguments_for_display.get("file_path", "?"))
        old_string = ctx.arguments.get("old_string")
        if not isinstance(old_string, str) or not old_string:
            return Text.assemble(
                (GLYPHS["warning"], "danger"),
                " ",
                (messages.text("tools.filesystem.update.missing_old_string"), "body"),
            )

        preview = ctx.preview
        if preview is not None and preview.tool == "update_file":
            if preview.kind == "error":
                note = messages.text("tools.filesystem.update.will_not_apply", error=preview.error)
                return Text.assemble((GLYPHS["warning"], "danger"), " ", (note, "body"))
            header = Text()
            count = preview.match_count
            # 多处命中是 update_file 最常见的意外，所以计数本身着 warning；
            # 单处是正常路径，muted。措辞两分支共用同一个计数格式化器。
            header.append(count_phrase(count, "occurrence"), style="warning" if count > 1 else "muted")
            preview_path = preview.path or path
            return block(
                header,
                render_review_diff(preview.diff, lang=guess_lang(preview_path)),
                form=form,
                rule_style=rule_style,
            )

        header = Text(messages.text("tools.filesystem.update.diff_no_context"), style="muted")
        new_string = ctx.arguments.get("new_string", "")
        if not isinstance(new_string, str):
            new_string = ""
        diff = f"--- {path} (before)\n+++ {path} (after)\n@@ -1,1 +1,1 @@\n-{old_string}\n+{new_string}"
        return block(header, render_review_diff(diff, lang=guess_lang(path)), form=form, rule_style=rule_style)

    def approval_title_suffix(self, ctx):
        return str(ctx.arguments_for_display.get("file_path", "") or "")

    def render_details(self, ctx, *, note=None, duration_ms=None):
        return _write_details(ctx)

    def result_bullet_style(self, ctx):
        return "success" if ctx.status == "ok" else "danger"

    def render_result(self, ctx):
        path = str(ctx.arguments_for_display.get("file_path", "?"))
        if ctx.status != "ok":
            # Carry the path on failure too: an auto-approved update drops its call
            # block, so this error head is the only place the target file appears.
            return result_block("update_file", ctx.status, ctx.result_text, extra=path, kind="error")
        # The result text is diff-less now; the execution-time diff rides the
        # completed event as result.display_diff, so live and replay both show
        # it — in full: update_file edits are small and targeted, unlike
        # write_file's whole-file material. After a human approval the result
        # detail is suppressed to a status line (the approval panel already
        # showed the diff).
        head = info_line("update_file", extra=path)
        if not ctx.display_diff:
            return head
        return block(head, render_review_diff(ctx.display_diff, lang=guess_lang(path)), form="rule")


register(ReadFileRenderer())
register(FindFilesRenderer())
register(ListDirectoryRenderer())
register(GrepRenderer())
register(RgRenderer())
register(FileInfoRenderer())
register(WriteFileRenderer())
register(UpdateFileRenderer())
