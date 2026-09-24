"""`/rollback` 的范围选单：预览是与菜单同生共死的瞬态 header。

预览不进 scrollback，理由与审批面板同构（`approval.py`）：它是**做决定时**的
上下文，不是记录。回滚成功后紧接着会重打整份 transcript，预览若留在上面就成了
指向已被覆盖的那段历史的残影。

`ui` 就是那个 `TerminalAdapter`，刻意不 import 它的类型——边是
`adapter → rollback`，反过来 import 回去就成环（同 `approval.py` 的约定）。
`ui` 需要提供：`_select_prompt`。
"""

from __future__ import annotations

from rich.console import Group, RenderableType
from rich.text import Text

from austere.app.views import RollbackChangeRow, RollbackPreviewView, RollbackScope
from austere.tui import messages
from austere.tui.console import get_console
from austere.tui.display import get_display
from austere.tui.layout import LABEL_SEP, key_value_lines, omitted_more_note
from austere.tui.menu_header import capture_menu_header
from austere.tui.theme import GLYPHS

#: 无冲突的文件改动最多列几行——它们只是「还有多少东西会被还原」的量感，
#: 脚注补上剩下的数目。冲突行不受这条限制（见 `_changes_value`）。
_PREVIEW_CHANGE_ROWS = 5


async def request_rollback_scope(ui, view: RollbackPreviewView) -> RollbackScope | None:
    """选回滚范围，预览作为瞬态 header 跟着菜单一起出现、一起擦除。

    `capture_menu_header` 说装不下时（非 tty 没有动态区，或冲突多到预览超出
    视口）才把预览打进 scrollback：宁可留下一段可滚动的记录，也不能让选项被
    顶出屏幕，或让用户在看不见冲突的情况下做决定。
    """
    get_display().hide()
    panel = _preview_panel(view)
    header = capture_menu_header(lambda console: console.print(panel))
    if header is None:
        get_display().begin_screen()
        get_console().print(panel)
        get_display().end_screen()
    selected = await ui._select_prompt(
        messages.text("adapter.select.rollback.title"),
        [
            ("1", _scope_row("conversation")),
            ("2", _scope_row("files")),
            ("3", messages.text("adapter.select.rollback.cancel")),
        ],
        default_index=0,
        allow_approval_mode_cycle=False,
        header=header,
    )
    if selected == "1":
        return "conversation"
    if selected == "2":
        return "all"
    return None


def _scope_row(name: str) -> str:
    """回滚范围选单的一行：`<label> · <hint>`（两半各带各的样式，各是一条）。"""
    label = messages.text(f"adapter.select.rollback.{name}.label")
    hint = messages.text(f"adapter.select.rollback.{name}.hint")
    return f"{label}{LABEL_SEP}{hint}"


def _preview_panel(view: RollbackPreviewView) -> RenderableType:
    fields = key_value_lines(
        [
            (messages.text("adapter.select.rollback.preview.target"), view.target_label),
            (messages.text("adapter.select.rollback.preview.changes"), _changes_value(view)),
        ],
        key_style="muted",
        val_style="body",
    )
    if not view.unknown_side_effects:
        return fields
    # 副作用是警告不是字段：进 key 列会把它那一长串键名的宽度摊给上面两行的
    # value 列，而它说的恰恰是「回滚管不到的那部分」。
    warning = messages.text(
        "adapter.select.rollback.preview.side_effects",
        tools=", ".join(view.unknown_side_effects),
    )
    return Group(fields, Text.assemble((GLYPHS["warning"], "warning"), " ", (warning, "body")))


def _changes_value(view: RollbackPreviewView) -> str:
    if not view.changes:
        return messages.text("adapter.select.rollback.preview.no_changes")
    # 冲突行一条都不截：被藏起来的冲突正是 `--force` 会静默覆盖、不带 `--force`
    # 又会挡住整次回滚的那一条。它多到撑破视口时，`capture_menu_header` 会让
    # 整块预览退回 scrollback——那是可滚动的，截断不是。
    conflicts = [change for change in view.changes if change.conflict]
    clean = [change for change in view.changes if not change.conflict]
    shown = clean[: max(0, _PREVIEW_CHANGE_ROWS - len(conflicts))]
    rows = [_change_row(change) for change in (*conflicts, *shown)]
    hidden = len(clean) - len(shown)
    if hidden:
        rows.append(omitted_more_note(hidden, noun="file"))
    # 同一格里的多行：value 列自己对齐续行，不用第二个布局原语。
    return "\n".join(rows)


def _change_row(change: RollbackChangeRow) -> str:
    row = f"{change.action}{LABEL_SEP}{change.path}"
    if not change.conflict:
        return row
    conflict = messages.text("adapter.select.rollback.preview.conflict")
    return f"{row}{LABEL_SEP}{conflict}{LABEL_SEP}{change.conflict}"
