"""选单动态区 header 的捕获：Rich 块 → prompt_toolkit 头，装不下就不给。

`approval.py` 的审批面板与 `rollback.py` 的回滚预览都把上下文挂在选单的 header
上（与菜单同生共死）。两者的**排版**各是各的（前者带 ● marker 与顶线，后者是
一块字段行），共用的只有这条判定：有没有动态区、以及它连同菜单还装不装得下。
判定只有一处，是因为它错了两边的失败形态一样——选项被顶出视口，用户看不见
自己要选的东西。
"""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache
from io import StringIO

from prompt_toolkit.application.current import get_app_or_none
from prompt_toolkit.formatted_text import ANSI, AnyFormattedText

from austere.tui.console import AustereConsole, create_console, get_console, interactive_terminal
from austere.tui.transcript.render import ansi_rows

#: 选单在 header 下方要占的行数（标题、选项、提示与它们之间的空行）加一点余量。
#: header 高过这条线就会把选项挤出视口——prompt_toolkit 的非全屏渲染按
#: `min(preferred_height, size.rows)` 截屏，砍掉的正是下面那截。
_MENU_OVERHEAD_ROWS = 12


def capture_menu_header(render: Callable[[AustereConsole], None]) -> AnyFormattedText | None:
    """把 `render` 打出来的内容捕获成选单 header；装不下时返回 None。

    返回 None 有两种情形：没有动态区（非 tty），或内容连同菜单高过视口。两种
    情形下调用方都该把它打进 scrollback——那里可以滚动回看，而被截掉的
    header 谁也看不见。
    """
    if not interactive_terminal():
        return None
    console = get_console()
    if console.transcript is not None:

        @lru_cache(maxsize=1)
        def at_width(width: int):
            offscreen = create_console(
                file=StringIO(), width=width, force_terminal=True, color_system="truecolor", no_color=console.no_color
            )
            with offscreen.capture() as captured:
                render(offscreen)
            fragments = []
            for row in ansi_rows(captured.get()):
                if fragments:
                    fragments.append(("", "\n"))
                fragments.extend(row)
            return fragments

        def fragments():
            # Rich's detected/configured width can differ from the active viewport.
            # Capture at the UI width so pre-wrapped rows are not cropped there.
            app = get_app_or_none()
            width = app.output.get_size().columns if app is not None else console.width
            return at_width(width)

        # A control that knows the width it was actually given (the preview
        # inside a framed panel is narrower than the terminal by the frame)
        # asks for exactly that width instead.
        fragments.at_width = at_width
        return fragments
    with console.capture() as capture:
        render(console)
    ansi = capture.get()
    if ansi.count("\n") > console.size.height - _MENU_OVERHEAD_ROWS:
        return None
    return ANSI(ansi.rstrip("\n"))
