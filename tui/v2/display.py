"""Display manager — single Rich Live coordinating spinner / markdown stream.

设计要点
========
- Rich 限制：同一 Console 上同一时刻只允许一个 Live 活动。
- 因此整个 v2 TUI 用单例 DisplayManager 持有这唯一一个 Live，在 3 种模式间切换：
    idle       —— 无 Live，console.print() 走正常路径
    thinking   —— Live(Spinner, transient=True)，停止时清掉
    streaming  —— Live(Markdown(in_progress_tail)) + 已完成段落 commit 到 scrollback
- 状态切换都先 _teardown_live() 再 start，避免 LiveError。
- 任何静态渲染（工具盒子、approval 面板、错误等）都必须先 hide()，否则会
  被插到 Live 之上导致显示错乱。events.py 在分发非流事件前会调用 hide。

Streaming markdown 增量 commit
==============================
若把整个累积 buffer 一直放在 Live 里 update，当内容超出屏幕高度时 Rich 的
每次重渲染都会把当前完整 buffer 的快照固化到 scrollback —— 用户向上滚就看到
一堆重复中间快照。

解决：每收到 delta 后，把 buffer 中**已完成的段落**（\\n\\n 边界且不在 fenced
code block 内）通过 `console.print()` 提交到 scrollback（Rich Live 自动让 print
出现在 Live 之上），Live 内只保留正在写的最后一段。这是 Rich 推荐的 streaming
log 模式，避免 Live 区域无限增长。
"""

from __future__ import annotations

import asyncio
import time

from rich.live import Live
from rich.markdown import Markdown
from rich.spinner import Spinner
from rich.text import Text

from tui.v2.console import get_console
from tui.v2.theme import GLYPHS


_REFRESH_PER_SECOND = 10
_THINKING_TICK = 0.15


class DisplayManager:
    def __init__(self) -> None:
        self._live: Live | None = None
        self._mode: str = "idle"
        self._md_buffer: str = ""
        self._spinner: Spinner | None = None
        self._thinking_started: float | None = None
        self._timer_task: asyncio.Task[None] | None = None
        self._compact_needs_newline = False

    @property
    def mode(self) -> str:
        return self._mode

    # ── thinking ───────────────────────────────────────────────────────────

    def show_thinking(self) -> None:
        if self._mode == "thinking":
            return
        self._teardown_live()
        self._spinner = Spinner(
            GLYPHS["spinner"],
            text=Text("thinking", style="thinking"),
            style="thinking",
        )
        self._live = Live(
            self._spinner,
            console=get_console(),
            transient=True,
            refresh_per_second=_REFRESH_PER_SECOND,
        )
        self._live.start()
        self._thinking_started = time.time()
        self._mode = "thinking"
        self._start_timer()

    # ── markdown stream ────────────────────────────────────────────────────

    def feed_markdown(self, delta: str) -> None:
        if not delta:
            return
        if self._mode != "streaming":
            self._teardown_live()
            self._md_buffer = ""
            self._live = Live(
                Text(""),
                console=get_console(),
                refresh_per_second=_REFRESH_PER_SECOND,
                vertical_overflow="crop",
            )
            self._live.start()
            self._mode = "streaming"
        self._md_buffer += delta
        self._commit_completed_paragraphs()
        if self._live is not None:
            tail = self._md_buffer
            self._live.update(Markdown(tail) if tail.strip() else Text(""))

    def _commit_completed_paragraphs(self) -> None:
        """把 buffer 中已完成的段落提交到 scrollback，仅留正在写的尾部在 Live。

        段落边界 = 一个空行（连续两个 \\n），且当前不在 fenced code block 内。
        在 code block 内的 \\n\\n 不算边界，避免把代码切两半。
        """
        commit_end = _find_last_safe_commit_pos(self._md_buffer)
        if commit_end <= 0 or self._live is None:
            return
        committed = self._md_buffer[:commit_end].rstrip("\n")
        self._md_buffer = self._md_buffer[commit_end:]
        if committed:
            # console.print() while Live is active → Rich 自动把内容打在 Live 之上
            get_console().print(Markdown(committed))

    def print_compact_text(self, text: str) -> None:
        """compact 节点输出不进 markdown 流，直接逐字打印。"""
        if not text:
            return
        if self._mode != "compact":
            self.hide()
            self._mode = "compact"
        get_console().out(text, end="")
        self._compact_needs_newline = not text.endswith("\n")

    # ── transitions ────────────────────────────────────────────────────────

    def hide(self) -> None:
        """提交当前 Live：spinner 会消失，markdown 内容会留住。

        streaming 模式下，buffer 里可能还有未到 \\n\\n 边界的尾段：先在 Live
        关闭前用 console.print() 把它印到正常 scrollback，再 teardown Live，
        最后追加 1 空行作与下一个块（工具/approval/输入框）的视觉间隔。
        """
        was_streaming = self._mode == "streaming"
        was_compact = self._mode == "compact"
        if was_compact and self._compact_needs_newline:
            get_console().out("")
            self._compact_needs_newline = False
        if was_streaming and self._md_buffer.strip() and self._live is not None:
            tail = self._md_buffer.rstrip("\n")
            self._md_buffer = ""
            # 先让 Live 渲染空 Text，避免 stop 时把残留尾段又再次绘一次
            self._live.update(Text(""))
            get_console().print(Markdown(tail))
        self._teardown_live()
        self._md_buffer = ""
        self._mode = "idle"
        if was_streaming:
            get_console().line(1)

    def reset(self) -> None:
        """彻底清状态，REPL 每轮开始时调用。"""
        self.hide()
        self._md_buffer = ""
        self._compact_needs_newline = False

    def shutdown(self) -> None:
        self.reset()

    # ── internals ──────────────────────────────────────────────────────────

    def _teardown_live(self) -> None:
        self._cancel_timer()
        if self._live is not None:
            try:
                self._live.stop()
            except Exception:
                pass
            self._live = None
        self._spinner = None
        self._thinking_started = None

    def _start_timer(self) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._timer_task = loop.create_task(self._tick_thinking())

    def _cancel_timer(self) -> None:
        if self._timer_task is not None and not self._timer_task.done():
            self._timer_task.cancel()
        self._timer_task = None

    async def _tick_thinking(self) -> None:
        try:
            while self._mode == "thinking" and self._spinner is not None:
                elapsed = time.time() - (self._thinking_started or time.time())
                text = Text()
                text.append("thinking", style="thinking")
                text.append(f"  {GLYPHS['label_sep']}  ", style="muted")
                text.append(f"{elapsed:0.1f}s", style="muted")
                self._spinner.update(text=text)
                await asyncio.sleep(_THINKING_TICK)
        except asyncio.CancelledError:
            pass


def _find_last_safe_commit_pos(buffer: str) -> int:
    """Return the latest position (exclusive) up to which `buffer` can be safely
    committed to scrollback.

    Safe boundary = a blank line that is NOT inside a fenced ``` code block.
    Returns 0 if no safe boundary exists yet.

    Algorithm: scan lines, toggle `in_code` on ``` markers, track running
    position. Whenever we see a blank line outside a code block (and there is
    prior content), record the position just AFTER that blank line — that's
    where remaining (in-progress) content starts.
    """
    in_code = False
    last_commit_end = 0
    pos = 0
    has_content_before = False
    for line in buffer.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            has_content_before = True
            pos += len(line)
            continue
        if not in_code and stripped == "":
            if has_content_before:
                last_commit_end = pos + len(line)
        else:
            has_content_before = True
        pos += len(line)
    return last_commit_end


_display: DisplayManager | None = None


def get_display() -> DisplayManager:
    global _display
    if _display is None:
        _display = DisplayManager()
    return _display


def reset_display() -> None:
    global _display
    if _display is not None:
        _display.shutdown()
    _display = None
