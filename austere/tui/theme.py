"""Atelier theme — warm-pigment palette for v2 TUI.

所有颜色集中点。渲染层禁止写裸色，必须从此处的 style key 取。
单一暖色 accent (terracotta) 对应人类视角；冷色 tool (slate blue) 对应机器视角。
"""

from __future__ import annotations

from rich.theme import Theme

PALETTE = {
    "body": "default",
    "muted": "#a8a39a",
    "subtle": "#6a655d",
    "accent": "#e88a6a",
    "tool": "#8aaabe",
    "thinking_color": "#a8a39a",
    "success": "#8ab57a",
    "warning": "#dcb870",
    "danger": "#d07060",
    # Approval-mode chips (see prompt.py toolbar.mode.*): auto_edits takes a
    # cool hue so it never reads as the warm safe/danger anchors.
    "mode_auto_edits": "#6fa89e",  # teal — auto edits, safety-reviewed commands
    "code_fg": "#dcd8cc",
    "code_bg": "#1c1a18",
    "inline_code": "#a6cce0",
}


ATELIER_THEME = Theme(
    {
        "body": PALETTE["body"],
        "muted": PALETTE["muted"],
        "subtle": PALETTE["subtle"],
        "accent": PALETTE["accent"],
        "tool": PALETTE["tool"],
        "thinking": f"{PALETTE['thinking_color']} italic",
        "success": PALETTE["success"],
        "warning": PALETTE["warning"],
        "danger": PALETTE["danger"],
        # Arrow on an echoed/replayed user message in the transcript: dim gray
        # (the live input arrow is white; history recedes).
        "prompt": PALETTE["subtle"],
        "user_input": PALETTE["body"],
        # Echoed user message in the transcript — subtle full-width highlight.
        "user_message": "on #2a2622",
        "rule": PALETTE["subtle"],
        "label": f"{PALETTE['muted']}",
        "label.tool": f"{PALETTE['tool']}",
        "label.compact": f"{PALETTE['muted']} italic",
        "left_rule": PALETTE["subtle"],
        "left_rule.tool": PALETTE["tool"],
        "left_rule.accent": PALETTE["accent"],
        "left_rule.warning": PALETTE["warning"],
        "left_rule.danger": PALETTE["danger"],
        "code": f"{PALETTE['code_fg']}",
        # diff: 增删行用低饱和背景；行内真正变化的片段再用更亮背景强调。
        "diff.add": "default on #003806",
        "diff.add.gutter": f"{PALETTE['muted']} on #003806",
        "diff.add.emphasis": "on #0a7a17",
        "diff.remove": "default on #590000",
        "diff.remove.gutter": f"{PALETTE['muted']} on #590000",
        "diff.remove.emphasis": "on #a81818",
        "diff.hunk": "yellow bold",
        "diff.header": "bold",
        "diff.context": "default",
        "tool.name": f"{PALETTE['tool']} bold",
        "tool.arg_key": PALETTE["muted"],
        "tool.arg_val": PALETTE["body"],
        "banner.title": f"{PALETTE['body']} bold",
        "banner.meta": PALETTE["muted"],
        # 工具审批块用机器视角的冷色(tool blue),与工具调用块同族;
        # 明细 key 与选择菜单一同收成灰/白(对齐 ask_user_question 向导),
        # 不再用 accent 橙——橙只留给横幅/历史等非交互标记。
        "approval.head": f"{PALETTE['tool']} bold",
        "approval.key": PALETTE["muted"],
        "approval.value": "bold",
        "approval.hint": "default",
        "markdown.h1": "bold",
        "markdown.h2": "bold",
        "markdown.h3": "bold",
        "markdown.h4": "bold",
        "markdown.h5": "bold",
        "markdown.h6": "bold",
        "markdown.item": "default",
        "markdown.item.bullet": "default",
        "markdown.item.number": "default",
        "markdown.link": "default",
        "markdown.link_url": "default",
        "markdown.code": f"{PALETTE['inline_code']} bold",
        "markdown.code_block": f"default on {PALETTE['code_bg']}",
        "markdown.block_quote": "default",
        "markdown.hr": "default",
        "markdown.table.border": "default",
        "markdown.table.header": "bold",
        "markdown.em": "default",
        "markdown.emph": "default",
        "markdown.strong": "bold",
    }
)


GLYPHS = {
    "left_rule": "│",
    "sub_item": "⎿",
    "section_rule": "─",
    # Context gauge on the status row. Heavy/light box-drawing rather than
    # blocks: the two weights join into ONE unbroken line, so the gauge reads
    # as a miniature of the `section_rule` rules bracketing the input box.
    "gauge_filled": "━",
    "gauge_empty": "─",
    "prompt_prefix": "›",
    "menu_cursor": "›",
    "response_prefix": "●",
    "label_sep": "·",
    "spinner": "dots",
    "done": "✓",
    "canceled": "✕",
    # Turn marker for a turn that ended with background work still running:
    # neither finished (✓) nor aborted (✕).
    "running": "◐",
}
