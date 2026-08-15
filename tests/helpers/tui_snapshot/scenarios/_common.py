"""场景共享的小工具与固定素材：直接打印 renderable、占位标记、共享字面量。"""

from __future__ import annotations

from rich.text import Text

from austere.tui.console import get_console

#: 跨族共享的固定素材——同一事实只保留一份字面量。
PLAN_DOCUMENT = "# 计划\n\n1. 先建立快照基线\n2. 再清死代码\n3. 最后收敛 token 层"
SHA256_HELLO = "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"  # sha256("hello")

#: renderer 返回 None（静默成功）时写入快照的占位行——空产物无法区分
#: 「本来就不渲染」与「场景没跑」，占位行让两者可辨，也让「开始渲染了」
#: 在 diff 里显式出现。
NO_RENDERABLE = "(no renderable)"


def print_renderable(renderable: object) -> None:
    console = get_console()
    if renderable is None:
        console.print(Text(NO_RENDERABLE, style="muted"))
    else:
        console.print(renderable)


def print_marker(label: str) -> None:
    """场景内部的分节标记（设施自己的约定，muted 短线）。"""
    get_console().print(Text(f"—— {label} ——", style="muted"))
