"""Display manager — single Rich Live coordinating spinner / markdown stream.

设计要点
========
- Rich 限制：同一 Console 上同一时刻只允许一个 Live 活动。
- 因此整个 v2 TUI 用单例 DisplayManager 持有这唯一一个 Live，在 3 种模式间切换：
    idle       —— 无 Live，console.print() 走正常路径
    thinking   —— Live(Spinner, transient=True)，停止时清掉
    streaming  —— 已稳定块即时 Markdown 渲染，Live(Text(status)) 显示未稳定尾部
- 状态切换都先 _teardown_live() 再 start，避免 LiveError。
- 任何静态渲染（工具盒子、approval 面板、错误等）都必须先 hide()，否则会
  被插到 Live 之上导致显示错乱。events.py 在分发非流事件前会调用 hide。

Streaming markdown commits
==========================
Markdown block semantics can span blank lines: loose lists, nested list
paragraphs, block quotes followed by rules, fenced blocks, and similar
constructs all depend on surrounding context. Rendering each completed
paragraph as an independent Markdown document loses that context and changes
line breaks.

The streaming path therefore commits only block-stable Markdown prefixes into
scrollback. The unstable tail stays in memory, and Live shows a transient
single-line status for that tail. When streaming finishes, hide() flushes the
remaining tail as Markdown.
"""

from __future__ import annotations

import asyncio
import random
import time

from rich.live import Live
from rich.spinner import Spinner
from rich.text import Text

from austere.tui.console import get_console
from austere.tui.markdown import CompactMarkdown
from austere.tui.markdown_stream import split_committable_markdown
from austere.tui.theme import GLYPHS

_REFRESH_PER_SECOND = 10
_THINKING_TICK = 0.15
_STREAM_STATUS_ROTATE_SECONDS = 10.0
_STREAM_STATUS_WORDS = (
    "scribbling",
    "drafting",
    "composing",
    "weaving",
    "shaping",
    "spooling",
    "unfolding",
)


class DisplayManager:
    def __init__(self) -> None:
        self._live: Live | None = None
        self._mode: str = "idle"
        self._md_buffer: str = ""
        self._spinner: Spinner | None = None
        self._thinking_started: float | None = None
        self._streaming_started: float | None = None
        self._stream_status_word: str = ""
        self._stream_status_next_rotate: float = 0.0
        self._timer_task: asyncio.Task[None] | None = None
        self._stream_has_blank_separator = False
        self._pending_blank_separator = False

    @property
    def mode(self) -> str:
        return self._mode

    # ── thinking ───────────────────────────────────────────────────────────

    def show_thinking(self) -> None:
        if self._mode == "streaming":
            # Some providers can interleave hidden reasoning after visible text
            # has started. Keep the visible markdown stream authoritative; if
            # we swap to a spinner here, the next text delta would restart the
            # stream and lose the accumulated buffer.
            return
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
            self._stream_has_blank_separator = False
            self._pending_blank_separator = False
            now = time.time()
            self._streaming_started = now
            self._reset_stream_status(now)
            self._spinner = Spinner(
                GLYPHS["spinner"],
                text=_stream_status_text(self._stream_status_word, 0.0),
                style="thinking",
            )
            self._live = Live(
                self._spinner,
                console=get_console(),
                transient=True,
                refresh_per_second=_REFRESH_PER_SECOND,
                vertical_overflow="crop",
            )
            self._live.start()
            self._mode = "streaming"
            self._start_timer()
        self._md_buffer += delta
        commit = split_committable_markdown(self._md_buffer)
        if commit is not None:
            self._md_buffer = commit.rest
            committed = commit.text
            if committed:
                self._flush_pending_blank_separator(committed)
                self._pause_live_for_output()
                get_console().print(CompactMarkdown(committed))
                self._resume_stream_live()
                if committed.endswith("\n\n"):
                    self._pending_blank_separator = True
                    self._stream_has_blank_separator = False
                else:
                    self._stream_has_blank_separator = False
        if self._spinner is not None:
            now = time.time()
            elapsed = now - (self._streaming_started or now)
            self._spinner.update(text=_stream_status_text(self._stream_status_label(now), elapsed))

    # ── transitions ────────────────────────────────────────────────────────

    def hide(self) -> None:
        """提交当前 Live：spinner 会消失，markdown 内容会留住。

        streaming 模式下，buffer 里只保留尚未稳定提交的尾部。关闭 Live 后，
        将剩余尾部 Markdown 打印到正常 scrollback。
        """
        was_streaming = self._mode == "streaming"
        final_markdown = None
        if was_streaming and self._md_buffer.strip():
            final_markdown = self._md_buffer.rstrip("\n")
        if was_streaming and self._live is not None:
            # 先让 Live 渲染空 Text，避免 stop 时把预览尾段又再次绘一次
            self._live.update(Text(""))
        self._teardown_live()
        self._md_buffer = ""
        self._mode = "idle"
        if final_markdown:
            self._flush_pending_blank_separator(final_markdown)
            get_console().print(CompactMarkdown(final_markdown))
            self._stream_has_blank_separator = False
        elif self._pending_blank_separator:
            get_console().line(1)
            self._pending_blank_separator = False
            self._stream_has_blank_separator = True
        if was_streaming and not self._stream_has_blank_separator:
            get_console().line(1)
        self._stream_has_blank_separator = False
        self._pending_blank_separator = False

    def reset(self) -> None:
        """彻底清状态，REPL 每轮开始时调用。"""
        self.hide()
        self._md_buffer = ""
        self._stream_has_blank_separator = False
        self._pending_blank_separator = False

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
        self._streaming_started = None
        self._stream_status_word = ""
        self._stream_status_next_rotate = 0.0

    def _pause_live_for_output(self) -> None:
        if self._live is None:
            return
        self._cancel_timer()
        self._live.update(Text(""))
        try:
            self._live.stop()
        except Exception:
            pass
        self._live = None
        self._spinner = None

    def _resume_stream_live(self) -> None:
        if self._mode != "streaming" or self._live is not None:
            return
        now = time.time()
        if self._streaming_started is None:
            self._streaming_started = now
        text = _stream_status_text(self._stream_status_label(now), now - (self._streaming_started or now))
        self._spinner = Spinner(
            GLYPHS["spinner"],
            text=text,
            style="thinking",
        )
        self._live = Live(
            self._spinner,
            console=get_console(),
            transient=True,
            refresh_per_second=_REFRESH_PER_SECOND,
            vertical_overflow="crop",
        )
        self._live.start()
        self._start_timer()

    def _flush_pending_blank_separator(self, next_markdown: str) -> None:
        if not self._pending_blank_separator:
            return
        get_console().line(1)
        self._stream_has_blank_separator = True
        self._pending_blank_separator = False

    def _start_timer(self) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._timer_task = loop.create_task(self._tick_status())

    def _cancel_timer(self) -> None:
        if self._timer_task is not None and not self._timer_task.done():
            self._timer_task.cancel()
        self._timer_task = None

    async def _tick_status(self) -> None:
        try:
            while self._mode in {"thinking", "streaming"} and self._spinner is not None:
                if self._mode == "thinking":
                    elapsed = time.time() - (self._thinking_started or time.time())
                    text = Text()
                    text.append("thinking", style="thinking")
                    text.append(f"  {GLYPHS['label_sep']}  ", style="muted")
                    text.append(f"{elapsed:0.1f}s", style="muted")
                    text.append(f"  {GLYPHS['label_sep']}  ", style="muted")
                    text.append("Esc stop", style="muted")
                    self._spinner.update(text=text)
                else:
                    now = time.time()
                    elapsed = now - (self._streaming_started or now)
                    self._spinner.update(text=_stream_status_text(self._stream_status_label(now), elapsed))
                await asyncio.sleep(_THINKING_TICK)
        except asyncio.CancelledError:
            pass

    def _reset_stream_status(self, now: float) -> None:
        self._stream_status_word = _choose_stream_status_word()
        self._stream_status_next_rotate = now + _STREAM_STATUS_ROTATE_SECONDS

    def _stream_status_label(self, now: float) -> str:
        if not self._stream_status_word:
            self._reset_stream_status(now)
        elif now >= self._stream_status_next_rotate:
            self._stream_status_word = _choose_stream_status_word(self._stream_status_word)
            self._stream_status_next_rotate = now + _STREAM_STATUS_ROTATE_SECONDS
        return self._stream_status_word


def _choose_stream_status_word(current: str | None = None) -> str:
    choices = [word for word in _STREAM_STATUS_WORDS if word != current]
    return random.choice(choices or list(_STREAM_STATUS_WORDS))


def _stream_status_text(label: str, elapsed: float) -> Text:
    text = Text(label, style="thinking")
    text.append(f"  {GLYPHS['label_sep']}  ", style="muted")
    text.append(f"{elapsed:0.1f}s", style="muted")
    text.append(f"  {GLYPHS['label_sep']}  ", style="muted")
    text.append("Esc stop", style="muted")
    return text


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
