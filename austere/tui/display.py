"""Display manager — streaming state coordinator (no Rich Live).

设计要点
========
- TTY 用一个常驻全屏 prompt_toolkit Application 承载聊天、输入与状态栏；
  非 TTY 保留 Rich 文本输出。这里不持有 Rich Live。
- DisplayManager 单例只负责「流式状态」：在 3 种模式间切换，并把动态状态
  (spinner/计时/工具输出尾巴) 通过访问器交给 frontend 渲染进 bottom_toolbar：
    idle       —— 无流式状态
    thinking   —— 思考中,状态栏显示 "thinking · {elapsed}s · Esc stop"
    streaming  —— 全屏中稳定块缓存、未稳定尾部可更新，由 ticker 合并刷新；
                  文本模式以 300ms cadence 提交稳定块，hide() 强制收尾
    tool_output—— 工具实时输出的最后 N 行交给状态栏滚动显示(不刷屏)
- 任何静态渲染(工具盒子、approval 面板、错误等)都先 hide() 提交当前尾巴,
  再用 Rich Console 打印。events.py 在分发非流事件前会调用 hide。
- 状态栏的动画由 `_tick_status` 定时调用注册的 invalidate hook 触发,让常驻
  prompt 重绘以刷新计时。

Streaming markdown commits
==========================
Markdown block semantics can span blank lines: loose lists, nested list
paragraphs, block quotes followed by rules, fenced blocks, and similar
constructs all depend on surrounding context. Rendering each completed
paragraph as an independent Markdown document loses that context and changes
line breaks.

The streaming path therefore commits only block-stable Markdown prefixes into a
deferred transcript buffer. The frontend flushes that buffer at a short cadence
to reduce prompt_toolkit run_in_terminal flicker, while the unstable tail stays
in memory; hide() force-flushes both.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from rich.text import Text

from austere.tui import messages
from austere.tui.console import get_console
from austere.tui.layout import LABEL_SEP, display_tool_name, rotate_word
from austere.tui.markdown import (
    CompactMarkdown,
    split_committable_markdown,
    split_markdown_blocks,
)
from austere.tui.theme import GLYPHS
from austere.tui.transcript.stream import MarkdownTranscriptStream

_STREAM_STATUS_ROTATE_SECONDS = 10.0
_STREAM_TRANSCRIPT_FLUSH_INTERVAL = 0.30
_TOOL_OUTPUT_REDRAW_INTERVAL = 0.05
_TOOL_TAIL_LINES = 8
_STREAM_STATUS_WORD_KEYS = (
    "display.status.word.scribbling",
    "display.status.word.drafting",
    "display.status.word.composing",
    "display.status.word.weaving",
    "display.status.word.shaping",
    "display.status.word.spooling",
    "display.status.word.unfolding",
)


def _stream_status_words() -> tuple[str, ...]:
    """本次渲染时解析出的流式状态词表（D8 裁决保留轮换）。不做模块级常量：
    那会把 locale 固化在 import 期，D12 的来源接线一落地就失效。"""
    return tuple(messages.text(key) for key in _STREAM_STATUS_WORD_KEYS)


@dataclass(frozen=True)
class StreamStatus:
    """Snapshot the frontend renders into the bottom toolbar execution row."""

    kind: str  # "thinking" | "streaming" | "tool_output" | "safety_review"
    label: str
    elapsed: float


@dataclass(frozen=True)
class ToolTail:
    """The rolling tail of a streaming tool's output, shown in the toolbar."""

    name: str
    # Plain lines: stdout and stderr render identically (D1 — no marker, no
    # distinct colour), so the stream a line came from stops mattering once it
    # IS a line. The stream tag survives only inside the events-side window,
    # where it decides whether a partial chunk continues the pending line.
    lines: tuple[str, ...]
    # The running command (merged-execution tools): shown in the tail head so
    # the transcript-side call block can wait for the merged completion.
    command: str = ""
    # Head-line suffix owned by the renderer (bash: the model's explanation).
    # The committed block's head already carries it, so without this the live
    # head would be the only place that cannot say WHY the tool is running.
    head_suffix: str = ""
    # Tool calls counted so far in this tool's own output (the exploration
    # subagent's `→ …` trail); 0 for every tool that has no countable stream.
    tool_calls: int = 0
    styled_lines: tuple[Text, ...] | None = None


@dataclass(frozen=True)
class ReadBatchView:
    """Live overlay for an in-flight read-only batch, shown above the spinner.

    Renders as up to four rows: the running "2b" tally (``summary``), then the
    latest ≤2 ops in detail (``recent``, oldest→newest, drawn with a ``⎿``
    branch), then a ``+N more`` footer (``overflow``) for the older ops already
    folded into the tally. This overlay is orthogonal to the display ``_mode`` —
    it sits above the thinking/running spinner and both show at once. Ephemeral:
    never persisted, cleared when the batch commits its 2b summary to scrollback.
    """

    summary: tuple[tuple[str, int], ...]  # (type label, count)
    recent: tuple[str, ...] = ()  # latest ≤2 detailed op lines, oldest→newest
    overflow: int = 0  # older ops folded into the tally, shown as "+N more"


@dataclass(frozen=True)
class WebActivityView:
    """Live overlay for an in-flight web_search / web_fetch, shown above the
    spinner while the network call runs. A single line (``label``) drawn with a
    left→right shimmer, like the read-only batch tally. Orthogonal to the
    display ``_mode`` and ephemeral: never persisted, cleared on completion.
    """

    label: str  # fully formatted, e.g. 'Searching · "query"' / "Fetching · apnews.com"


class DisplayManager:
    def __init__(self) -> None:
        self._mode: str = "idle"
        self._md_buffer: str = ""
        self._thinking_started: float | None = None
        self._streaming_started: float | None = None
        self._tool_output_started: float | None = None
        self._tool_output_name: str = "tool"
        self._tool_output_lines: list[str] = []
        self._tool_output_styled_lines: tuple[Text, ...] | None = None
        self._tool_output_command: str = ""
        self._tool_output_head_suffix: str = ""
        self._tool_output_tool_calls: int = 0
        self._safety_review_started: float | None = None
        self._safety_review_name: str = "tool"
        # Read-only batch overlay: orthogonal to _mode, lives above the spinner
        # while a read burst accumulates; None when no batch is open.
        self._read_batch: ReadBatchView | None = None
        # Web activity overlay: orthogonal to _mode, shown while a web_search /
        # web_fetch network call is in flight; None when nothing is running.
        self._web_activity: WebActivityView | None = None
        self._stream_status_word: str = ""
        self._stream_status_next_rotate: float = 0.0
        # Every committed Markdown block keeps one separating blank line.
        self._stream_printed_any = False
        # What the transcript currently ends with: "" (a blank line),
        # "tool_compact" (one-line tool summary), "tool_block" (multi-line
        # tool block) or "text". Owns the tool-block separator decision:
        # consecutive compact tool lines pack, everything else gets one blank.
        self._transcript_tail = ""
        self._deferred_markdown_chunks: list[str] = []
        self._last_transcript_flush: float | None = None
        self._redraw_hook: Callable[[], None] | None = None
        self._last_tool_redraw: float | None = None
        self._transcript_stream: MarkdownTranscriptStream | None = None
        self._stream_prior_tail = ""

    @property
    def mode(self) -> str:
        return self._mode

    def set_redraw_hook(self, hook: Callable[[], None] | None) -> None:
        """Register the frontend's invalidate so tool deltas can nudge a redraw."""
        self._redraw_hook = hook

    # ── thinking ───────────────────────────────────────────────────────────

    def show_thinking(self) -> None:
        if self._mode == "streaming":
            # Some providers can interleave hidden reasoning after visible text
            # has started. Keep the visible markdown stream authoritative; if we
            # swapped to a thinking status here, the next text delta would
            # restart the stream and lose the accumulated buffer.
            return
        if self._mode == "thinking":
            return
        self._mode = "thinking"
        self._thinking_started = time.time()

    # ── markdown stream ────────────────────────────────────────────────────

    def feed_markdown(self, delta: str) -> None:
        if not delta:
            return
        if self._mode != "streaming":
            self._md_buffer = ""
            self._deferred_markdown_chunks = []
            self._last_transcript_flush = None
            self._stream_printed_any = False
            now = time.time()
            self._streaming_started = now
            self._reset_stream_status(now)
            self._mode = "streaming"
            self._stream_prior_tail = self._transcript_tail
            store = get_console().transcript
            self._transcript_stream = (
                MarkdownTranscriptStream(store, gap_before=self._transcript_tail.startswith("tool"))
                if store is not None
                else None
            )
        self._md_buffer += delta
        commit = split_committable_markdown(self._md_buffer)
        if commit is not None:
            self._md_buffer = commit.rest
            committed = commit.text
            if committed:
                self._deferred_markdown_chunks.append(committed)

    # ── safety review ──────────────────────────────────────────────────────

    def show_safety_review(self, name: str) -> None:
        """LLM 命令安全审查进行中——瞬态进度住 spinner 行，不进 scrollback。"""
        if self._mode == "safety_review":
            self._safety_review_name = name
            return
        self._safety_review_name = name
        self._safety_review_started = time.time()
        self._mode = "safety_review"

    def clear_safety_review(self) -> None:
        """Verdict arrived (any outcome): drop the transient review status."""
        if self._mode == "safety_review":
            self._mode = "idle"

    # ── read-only batch overlay ──────────────────────────────────────────────

    def show_read_batch(self, view: ReadBatchView) -> None:
        """Set/refresh the read-only batch overlay (above the spinner).

        Orthogonal to _mode: a thinking/running spinner keeps showing below.
        Deliberately NOT cleared by hide() — a read completion calls hide() and
        the overlay must survive to the next op; only clear_read_batch() (batch
        commit) and reset() (turn boundary) drop it.
        """
        self._read_batch = view

    def clear_read_batch(self) -> None:
        self._read_batch = None

    def read_batch_view(self) -> ReadBatchView | None:
        return self._read_batch

    # ── web activity overlay ─────────────────────────────────────────────────

    def show_web_activity(self, view: WebActivityView) -> None:
        """Set the in-flight web_search/web_fetch overlay (above the spinner).

        Orthogonal to _mode and deliberately NOT cleared by hide(): the network
        call runs across event boundaries, so only clear_web_activity() (on
        completion/denial) and reset() (turn boundary) drop it.
        """
        self._web_activity = view

    def clear_web_activity(self) -> None:
        self._web_activity = None

    def web_activity_view(self) -> WebActivityView | None:
        return self._web_activity

    # ── tool output stream ─────────────────────────────────────────────────

    def show_tool_output_lines(
        self,
        name: str,
        lines: Sequence[str],
        command: str = "",
        head_suffix: str = "",
        tool_calls: int = 0,
        styled_lines: tuple[Text, ...] | None = None,
    ) -> None:
        if self._mode != "tool_output":
            self._md_buffer = ""
            self._deferred_markdown_chunks = []
            self._last_transcript_flush = None
            self._stream_printed_any = False
            self._tool_output_started = time.time()
            self._tool_output_command = ""
            self._tool_output_head_suffix = ""
            self._tool_output_tool_calls = 0
            self._mode = "tool_output"
        self._tool_output_name = name
        self._tool_output_lines = list(lines)
        self._tool_output_styled_lines = styled_lines
        # Both identifiers latch: only the first call (the held call block) knows
        # them, and the output deltas that follow must not blank them out.
        if command:
            self._tool_output_command = command
        if head_suffix:
            self._tool_output_head_suffix = head_suffix
        # The counter is the opposite case and must NOT latch: every delta
        # carries the current tally, and 0 is its legitimate value (the beat
        # before the subagent's first tool call).
        self._tool_output_tool_calls = tool_calls
        self._request_tool_redraw()

    def _request_tool_redraw(self) -> None:
        """Throttled invalidate so the tool-output tail tracks deltas tightly.

        The turn ticker still repaints as a backstop; this only closes the gap
        between a delta arriving and the toolbar tail updating, without raising
        the global redraw cadence.
        """
        if self._redraw_hook is None:
            return
        now = time.monotonic()
        if self._last_tool_redraw is not None and now - self._last_tool_redraw < _TOOL_OUTPUT_REDRAW_INTERVAL:
            return
        self._last_tool_redraw = now
        self._redraw_hook()

    # ── transitions ────────────────────────────────────────────────────────

    def hide(self) -> None:
        """Commit the current stream tail into scrollback and return to idle.

        streaming 模式下,buffer 里只保留尚未稳定提交的尾部;flush 后留住 markdown。
        """
        was_streaming = self._mode == "streaming"
        if was_streaming and self._transcript_stream is not None:
            self.flush_deferred_markdown(force=True)
            self._transcript_stream = None
            self._md_buffer = ""
        final_markdown = None
        if was_streaming and self._md_buffer.strip():
            final_markdown = self._md_buffer.rstrip("\n")
        self._md_buffer = ""
        self._tool_output_lines = []
        self._tool_output_styled_lines = None
        self._tool_output_command = ""
        self._tool_output_head_suffix = ""
        self._tool_output_tool_calls = 0
        self._mode = "idle"
        if was_streaming:
            chunks = list(self._deferred_markdown_chunks)
            self._deferred_markdown_chunks = []
            self._last_transcript_flush = None
            if final_markdown:
                chunks.append(final_markdown)
            for chunk in chunks:
                self._print_markdown_chunk(chunk)
            if self._stream_printed_any:
                get_console().line(1)
                self._transcript_tail = ""
        self._stream_printed_any = False

    def discard_stream(self) -> bool:
        """Drop the unflushed stream tail WITHOUT committing it to scrollback.

        Mid-stream retry path: the partial attempt is being discarded and the
        request restarted, so the pending tail must not be committed as if it
        were final output (hide() would). Text already flushed into scrollback
        is irrevocable — returns True when such text exists, so the retry
        notice can say so instead of claiming a full discard.
        """
        if self._mode != "streaming":
            return False
        if self._transcript_stream is not None:
            self._transcript_stream.discard()
            self._transcript_stream = None
            self._stream_printed_any = False
            self._transcript_tail = self._stream_prior_tail
        scrollback_has_attempt_text = self._stream_printed_any
        self._md_buffer = ""
        self._deferred_markdown_chunks = []
        self._last_transcript_flush = None
        self._mode = "idle"
        if self._stream_printed_any:
            get_console().line(1)
            self._transcript_tail = ""
        self._stream_printed_any = False
        return scrollback_has_attempt_text

    def reset(self, *, keep_transcript_tail: bool = False) -> None:
        """彻底清状态，REPL 每轮开始时调用。

        ``keep_transcript_tail=True`` 保留 transcript tail：它记的是 scrollback
        长什么样，而 scrollback 只增不改——轮次边界不改变最后打出去的是哪一行，
        欠的空行也就必须跨过这次重置（见 ``reset_display_for_turn``）。只跳过
        末尾那次无条件清零：``hide()`` 仍先跑，所以流已经落过盘、空行已经还过的
        情形里它自己把 tail 清空，这里不会把还清的债又记回去。
        """
        self.hide()
        self._md_buffer = ""
        self._deferred_markdown_chunks = []
        self._last_transcript_flush = None
        self._stream_printed_any = False
        if not keep_transcript_tail:
            self._transcript_tail = ""
        self._read_batch = None
        self._web_activity = None

    def shutdown(self) -> None:
        self.reset()

    # ── toolbar accessors ────────────────────────────────────────────────────

    def status_line(self) -> StreamStatus | None:
        """Dynamic execution status for the bottom toolbar; None when idle."""
        now = time.time()
        if self._mode == "thinking":
            label = messages.text("display.status.thinking")
            return StreamStatus("thinking", label, now - (self._thinking_started or now))
        if self._mode == "streaming":
            return StreamStatus("streaming", self._stream_status_label(now), now - (self._streaming_started or now))
        if self._mode == "tool_output":
            label = messages.text("display.status.running")
            return StreamStatus("tool_output", label, now - (self._tool_output_started or now))
        if self._mode == "safety_review":
            safety = messages.text("display.status.safety")
            label = f"{safety}{LABEL_SEP}{display_tool_name(self._safety_review_name)}"
            return StreamStatus("safety_review", label, now - (self._safety_review_started or now))
        return None

    def tool_tail(self) -> ToolTail | None:
        if self._mode != "tool_output":
            return None
        return ToolTail(
            self._tool_output_name,
            tuple(self._tool_output_lines[-_TOOL_TAIL_LINES:]),
            command=self._tool_output_command,
            head_suffix=self._tool_output_head_suffix,
            tool_calls=self._tool_output_tool_calls,
            styled_lines=(
                self._tool_output_styled_lines[-_TOOL_TAIL_LINES:]
                if self._tool_output_styled_lines is not None
                else None
            ),
        )

    def transcript_gap_before_tool(self, compact: bool) -> bool:
        """Decide the separating blank before a tool block; update the tail.

        紧凑摘要行之间紧排；大块（命令/结果体/diff）前后各留一个空行。
        正文流收尾（hide）会补空行并清账；仍留下的 text 是静态通知等未清偿的尾部。
        """
        tail = self._transcript_tail
        self._transcript_tail = "tool_compact" if compact else "tool_block"
        if tail in ("tool_block", "text"):
            return True
        return tail == "tool_compact" and not compact

    def flush_transcript_gap(self, *, include_text: bool = False) -> None:
        """Print the blank owed after tool blocks before a static print.

        ``include_text=True`` also settles a blank-less text tail (assistant
        stream, turn marker) — for standalone blocks like the wake-notice
        bubble that need a separating blank after any content.
        """
        if self._transcript_tail.startswith("tool") or (include_text and self._transcript_tail):
            get_console().line(1)
        self._transcript_tail = ""

    def owes_transcript_gap(self) -> bool:
        """True when scrollback ends blank-less (tool line / text).

        The live region is "the next renderer": it supplies its own leading
        blank exactly when the transcript still owes one.
        """
        return self._transcript_tail != ""

    def note_transcript_text(self) -> None:
        """Record a blank-less direct print (e.g. the user-message echo).

        Direct console prints bypass the tool/stream protocols; without this
        mark the tail state would still claim the transcript ends on a blank.
        """
        self._transcript_tail = "text"

    def begin_screen(self) -> None:
        """Open a screen-level print (slash screens, banner, replay, notices).

        Screens used to lead and trail with an unconditional blank of their own,
        which double-spaced whenever the transcript already owed one and left
        the tail state stale afterwards. They join the lazy-gap protocol here
        instead: take the owed blank on the way in, hand a new debt back on the
        way out (`end_screen`), and let whoever prints next settle it — the live
        region, the input box, or the following screen.

        The debt is taken on immediately, not at `end_screen`: a screen prints
        content right after this call, so from here on the transcript ends
        blank-less. Screens that nest (replay opens one, each entry inside opens
        its own) depend on that — otherwise the first entry would read the state
        as "already on a blank" and glue itself to the section rule above it.
        """
        self.flush_transcript_gap(include_text=True)
        self._transcript_tail = "text"

    def end_screen(self) -> None:
        """Close a screen-level print: owe the trailing blank, don't print it."""
        self._transcript_tail = "text"

    def flush_deferred_markdown(self, *, force: bool = False, now: float | None = None) -> bool:
        """Flush stable streaming markdown at a bounded cadence.

        Text-delta handling only enqueues stable markdown. The frontend ticker
        owns flushing so prompt redraws happen at a predictable low cadence.
        """
        if self._transcript_stream is not None:
            chunks = self._deferred_markdown_chunks
            self._deferred_markdown_chunks = []
            changed = self._transcript_stream.publish(chunks, self._md_buffer)
            self._stream_printed_any = bool(self._transcript_stream.ids)
            if self._stream_printed_any:
                self._transcript_tail = "text"
            return changed
        if not self._deferred_markdown_chunks:
            return False
        now = time.monotonic() if now is None else now
        if (
            not force
            and self._last_transcript_flush is not None
            and now - self._last_transcript_flush < _STREAM_TRANSCRIPT_FLUSH_INTERVAL
        ):
            return False
        chunks = list(self._deferred_markdown_chunks)
        self._deferred_markdown_chunks = []
        self._last_transcript_flush = now
        for chunk in chunks:
            self._print_markdown_chunk(chunk)
        return True

    # ── internals ──────────────────────────────────────────────────────────

    def _print_markdown_chunk(self, markdown: str) -> None:
        """Print a committed chunk block by block with deterministic spacing.

        Splitting per block makes spacing independent of how deltas were
        chunked. Paragraph boundaries stay visible just like headings and lists.
        """
        console = get_console()
        for block in split_markdown_blocks(markdown):
            if not block.strip():
                continue
            is_first = not self._stream_printed_any
            if is_first and self._transcript_tail.startswith("tool"):
                # Tool blocks no longer trail a blank; supply the tool→text gap.
                console.line(1)
            if self._stream_printed_any:
                console.line(1)
            if is_first:
                # The assistant marker identifies a speaker, not a running state.
                console.print(
                    CompactMarkdown(block),
                    marker=GLYPHS["response_prefix"],
                    marker_style="muted",
                )
            else:
                console.print(CompactMarkdown(block))
            self._transcript_tail = "text"
            self._stream_printed_any = True

    def _reset_stream_status(self, now: float) -> None:
        self._stream_status_word = rotate_word(_stream_status_words())
        self._stream_status_next_rotate = now + _STREAM_STATUS_ROTATE_SECONDS

    def _stream_status_label(self, now: float) -> str:
        if not self._stream_status_word:
            self._reset_stream_status(now)
        elif now >= self._stream_status_next_rotate:
            self._stream_status_word = rotate_word(_stream_status_words(), self._stream_status_word)
            self._stream_status_next_rotate = now + _STREAM_STATUS_ROTATE_SECONDS
        return self._stream_status_word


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


def reset_display_for_turn() -> None:
    """Turn-boundary reset: clears per-turn stream state IN PLACE.

    Two things a turn boundary must not destroy, both of which replacing the
    singleton (``reset_display``) does destroy:

    - The transcript tail. It records what SCROLLBACK ends with, and scrollback
      is append-only, so no turn boundary changes what the last printed line
      was. The lazy-gap protocol depends on that debt outliving the turn that
      took it on: a turn marker that ended blank-less (running subagent / task
      panel below it) owes its separating blank to whatever prints next, and
      for a background completion notice that "next" lands in the FOLLOWING
      turn — on the far side of this reset. Lose the tail and the notice asks
      ``flush_transcript_gap``, is told nothing is owed, and glues onto the
      marker.
    - The redraw hook. ``interactive_session`` registers it once against the
      instance live at the time and never re-registers, so a swapped instance
      leaves ``_request_tool_redraw`` a silent no-op for the rest of the
      session and the tool-output tail falls back to ticker cadence alone.

    ``reset_display`` stays the full teardown (session end, test isolation).
    """
    get_display().reset(keep_transcript_tail=True)
