"""prompt_toolkit 样式表：由 theme.py 的 token 派生。

派生规则（不变量 1/2）：
- 颜色一律取主题色板，本文件不写裸色。`control_*` token 已按 D17 裁决统一
  为 truecolor；D61 起暗/亮两套色板各自固定，启动时选定一套，表按主题名缓存。
- `menu.*` 与 `wizard.*` 两族类名保留（消费点与快照契约），但对应 key 的值由
  同一组共享常量派生，定义只剩一份。两族类名至今未合并：值同源之后合并只剩
  命名收益，却要动快照契约。
- `prompt` 这个 key 归本表所有：prompt_toolkit 会把 PromptSession 的整条
  message 隐式包进 `class:prompt`（库侧消费），不可改名。rich 侧的回显箭头
  样式因此叫 `user_message.prompt`（见 theme.py）。
- `selected` 同为库侧消费（BufferControl 默认注入的 HighlightSelectionProcessor
  发出 `class:selected`），删除会使输入框选区退成终端反色——保留。
"""

from __future__ import annotations

import os
from functools import cache

from prompt_toolkit.application.current import get_app_or_none
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.styles import Attrs, DynamicStyle, Style, StyleTransformation

from austere.tui.theme import DARK_DIFF_ADD_BG_256, PALETTES, active_theme

_TRUECOLOR_TERMS = frozenset({"truecolor", "24bit"})


def prompt_color_depth() -> ColorDepth | None:
    """Color depth for every prompt_toolkit app (D60).

    prompt_toolkit defaults to 256 colors and maps each truecolor style to the
    nearest palette entry, which turns the low-saturation dark grounds (diff
    rows, highlights) gray. Explicit overrides (NO_COLOR,
    PROMPT_TOOLKIT_COLOR_DEPTH) win; otherwise COLORTERM opts into truecolor,
    the same signal Rich uses. None defers to the output's own default.
    """
    from_env = ColorDepth.from_env()
    if from_env is not None:
        return from_env
    if os.environ.get("COLORTERM", "").strip().lower() in _TRUECOLOR_TERMS:
        return ColorDepth.TRUE_COLOR
    return None


class _DiffBackgroundTransformation(StyleTransformation):
    def transform_attrs(self, attrs: Attrs) -> Attrs:
        app = get_app_or_none()
        if (
            app is not None
            and app.color_depth == ColorDepth.DEPTH_8_BIT
            and active_theme() == "dark"
            and attrs.bgcolor == PALETTES["dark"]["diff_add_bg"].removeprefix("#")
        ):
            return attrs._replace(bgcolor=DARK_DIFF_ADD_BG_256.removeprefix("#"))
        return attrs

    def invalidation_hash(self) -> tuple[str, ColorDepth | None]:
        app = get_app_or_none()
        return active_theme(), app.color_depth if app is not None else None


# Apply after Rich/ANSI parsing, without altering retained or copied content.
PROMPT_STYLE_TRANSFORMATION = _DiffBackgroundTransformation()


# 选择菜单 / 向导共用的三档配色：聚焦读白、未聚焦读灰、容器压平背景。
# 不指定背景 = 用终端默认背景；noreverse/noinherit 清掉库默认的反色继承。
_CONTROL_FLAT = "bg:default noreverse noinherit"


@cache
def _build_prompt_style(theme: str) -> Style:
    p = PALETTES[theme]
    focus = f"{p['control_bright']} bold {_CONTROL_FLAT}"
    quiet = f"{p['muted']} {_CONTROL_FLAT}"
    return Style.from_dict(
        {
            "": "bg:default",
            # Live input arrow: bright (the transcript echoes it in dim gray via
            # theme.py `user_message.prompt` instead).
            "prompt": f"{p['control_bright']} bold",
            "muted": p["muted"],
            # 选择菜单统一走 ask_user_question 向导的灰/白配色（无 accent 橙）：
            # 聚焦项/标题/光标读白，未选中项与提示读灰，靠明度对比引导视线。
            "menu": _CONTROL_FLAT,
            "menu.title": focus,
            "menu.selected": focus,
            "menu.item": quiet,
            "menu.marker": focus,
            "menu.hint": quiet,
            "menu.description": quiet,
            # ask_user_question wizard: the same gray/white scheme, family kept
            # separate in name only (values derive from the constants above).
            "wizard.title": focus,
            "wizard.active": focus,
            "wizard.item": quiet,
            "wizard.hint": quiet,
            "selected": f"{p['accent']} bold {_CONTROL_FLAT}",
            "chat.selection": f"{p['control_bright']} bg:{p['highlight_bg']} noreverse",
            # Persistent status row: the approval mode leads, color-coded per mode;
            # the model is always a dim gray so the mode carries the eye. Separators
            # recede to `subtle` (the rule color) as quiet structure.
            # Colors: green (manual, human-gated) and red (auto, full autonomy)
            # anchor the ends; auto_edits takes a cool teal (a cousin of the safe
            # green). No yellow/orange on the MODE chip — the context gauge owns
            # amber (see toolbar.ctx.* below), and the two vocabularies stay apart:
            # green/teal/red = the autonomy you toggle, gray/amber/red = the budget
            # that drifts on its own.
            "toolbar.mode.manual": f"{p['success']} bold",
            "toolbar.mode.auto_edits": f"{p['mode_auto_edits']} bold",
            "toolbar.mode.full_auto": f"{p['danger']} bold",
            "toolbar.model": p["muted"],
            "toolbar.key": p["subtle"],
            "toolbar.value": f"{p['control_bright']} bold",
            "toolbar.sep": p["subtle"],
            "toolbar.hint": p["control_bright"],
            # Background-task chips. Unfocused they read as quiet state (same gray
            # as the model); the focused one takes the theme's low-key highlight
            # background (`highlight_bg`, shared with theme.py `user_message`) so
            # keyboard focus is legible without introducing a new accent color to
            # the row.
            "toolbar.chip": p["muted"],
            "toolbar.chip.focused": f"{p['control_bright']} bold bg:{p['highlight_bg']} noreverse noinherit",
            # Selected-row cursor `›` in the background task panels. Same focus
            # constant as the menus, its own name because a panel is not a menu.
            "toolbar.cursor": focus,
            # Execution status row + streaming tool-output tail (the live region).
            # The turning spinner glyph on the exec row: a quiet dark anchor while
            # the light sweeps the text beside it (see adapter._execution_row) —
            # deliberately NOT the in-progress color (进行中的语义色是 tool 蓝，
            # 这个字形是非语义锚点)。
            "toolbar.spinner": p["subtle"],
            # Task-panel in_progress marker `[>]`: machine at work, tool blue —
            # the same hue as the panels' breathing ● pulse.
            "toolbar.running": f"{p['tool']} bold",
            "toolbar.done": f"{p['success']} bold",
            "toolbar.status": p["muted"],
            "toolbar.tool.line": p["muted"],
            # Horizontal rules bracketing the persistent input box.
            "rule": f"{p['subtle']} noreverse noinherit",
            # Rounded frame around docked interactive surfaces (controls/frame.py,
            # D47): the border recedes like `rule`, the title reads like a menu
            # title, and the legend's key names read brighter than their actions.
            # `danger` marks a risky approval through the border, the way the old
            # top rule did with `left_rule.danger`.
            "frame.border": f"{p['subtle']} noreverse noinherit",
            "frame.border.danger": f"{p['danger']} noreverse noinherit",
            "frame.title": focus,
            "frame.title.detail": quiet,
            "frame.legend": quiet,
            "frame.legend.key": f"{p['control_bright']} {_CONTROL_FLAT}",
            "frame.note": quiet,
            # Rows of an expanded background group (live/panels.py, D48). The
            # selected row is highlighted edge to edge with the same low-key
            # background as a focused chip; an armed kill reads in the warning
            # color in the meta slot it replaces.
            "panel.row.label": p["tool_text"],
            "panel.row.meta": p["muted"],
            "panel.row.action": p["muted"],
            "panel.row.armed": f"{p['warning']} bold",
            # Background only: a foreground here would override the armed warning.
            "panel.row.selected": f"bg:{p['highlight_bg']} noreverse",
            "panel.row.focus": p["control_bright"],
            # Detail page: quiet field labels, values and the log tail in the
            # transcript's tool-text gray (ANSI colors in the log still apply).
            "panel.detail.label": p["muted"],
            "panel.detail.value": p["tool_text"],
            "panel.output": p["tool_text"],
            # Queued type-ahead lines shown above the input box.
            "pending.marker": f"{p['accent']} noreverse noinherit",
            "pending": f"{p['muted']} noreverse noinherit",
            # Context gauge. Three levels, each a distinct hue AND weight so the row
            # escalates twice over: quiet gray while there is room, amber once the
            # end is in sight, red once compaction is actually dropping content.
            # `calm` is deliberately as dim as `toolbar.model` — at low usage the
            # gauge should read as texture, not as a number demanding attention.
            "toolbar.ctx.empty": p["subtle"],
            "toolbar.ctx.calm": p["muted"],
            "toolbar.ctx.warn": f"{p['warning']} bold",
            "toolbar.ctx.danger": f"{p['danger']} bold",
            # 关键：覆盖 prompt_toolkit 自带的默认背景反色。
            # bottom-toolbar 默认是 'reverse'，会在深色终端上变白底。
            # completion-menu 默认是 lightgray 底，需要彻底清掉。
            "bottom-toolbar": "noreverse noinherit",
            "bottom-toolbar.text": "noreverse noinherit",
            "completion-menu": "noinherit",
            "completion-menu.completion": "noinherit",
            "completion-menu.completion.current": f"{p['control_completion_accent']} bold noinherit",
            "completion-menu.meta.completion": "noinherit",
            "completion-menu.meta.completion.current": f"{p['control_completion_accent']} noinherit",
            "auto-suggestion": p["control_ghost"],
        }
    )


# Resolved per render against the active theme, which is chosen at startup —
# after this module is imported — so the sheet cannot be built at import.
PROMPT_STYLE = DynamicStyle(lambda: _build_prompt_style(active_theme()))
