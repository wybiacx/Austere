"""turn 完成标记：`✓ <轮换词> · Xs` / `✕ stopped|canceled|error · Xs`。

live（`TerminalAdapter._end_turn`）与回放（`_on_turn_finished`）共用一个渲染函数，
所以 ✓/✕ 与耗时在回放中与当时一致；轮换词按 TURN_FINISHED 事件本身选取（D50），
回放与当时也一致。
"""

from __future__ import annotations

import zlib

from rich.console import Group
from rich.text import Text

from austere.app.frontend import Event
from austere.tui import messages
from austere.tui.console import get_console
from austere.tui.display import get_display
from austere.tui.layout import LABEL_SEP, count_phrase, format_turn_duration, rotate_word
from austere.tui.stream.call_blocks import _flush_interrupted_read_calls
from austere.tui.stream.read_batch import _flush_read_only_batch
from austere.tui.stream.state import get_event_stream_state
from austere.tui.theme import GLYPHS

# Success marker word: rotated so the completion line isn't always "done" (D8
# 裁决保留轮换)。目录直接存显示形——大小写变换是 locale 敏感的形态操作，
# 渲染层不做（不变量 11）。
_DONE_WORD_KEYS = (
    "stream.turn.done.done",
    "stream.turn.done.complete",
    "stream.turn.done.finished",
    "stream.turn.done.wrapped_up",
    "stream.turn.done.all_set",
)


def _done_words() -> tuple[str, ...]:
    """本次渲染时解析出的成功词表。不做模块级常量：那会把 locale 固化在
    import 期，D12 的来源接线一落地就失效。"""
    return tuple(messages.text(key) for key in _DONE_WORD_KEYS)


def done_word_key(event: Event) -> str:
    """The identity a turn's completion word is chosen from: the run and the
    TURN_FINISHED event's own timestamp, which the run store keeps — so the
    same turn reads the same live and after a resume or rollback (D50)."""
    return f"{event.run_id}:{event.ts:.6f}"


def _choose_done_word(key: str | None = None) -> str:
    """Pick a completion word, avoiding an immediate repeat.

    With a turn `key` the pick is a pure function of the turn — one hash, no
    chain through earlier turns, so a marker that one side prints and the
    other skips (a wake-bound live turn) cannot shift every word after it.
    Only a collision with the word just shown moves on by one. Without a key
    (no event to name the turn) the old random rotation stands.
    """
    state = get_event_stream_state()
    words = _done_words()
    if key is None:
        state.last_done_word = rotate_word(words, state.last_done_word)
        return state.last_done_word
    index = zlib.crc32(key.encode()) % len(words)
    if words[index] == state.last_done_word and len(words) > 1:
        index = (index + 1) % len(words)
    state.last_done_word = words[index]
    return state.last_done_word


def _background_clause(explorations: int, commands: int) -> str:
    """`2 explorations · 1 command in background`; empty when nothing runs."""
    sep = LABEL_SEP
    parts = [
        count_phrase(count, noun) for count, noun in ((explorations, "exploration"), (commands, "command")) if count > 0
    ]
    return messages.text("stream.turn.background", parts=sep.join(parts)) if parts else ""


def print_turn_finished(
    duration_ms: int,
    outcome: str,
    *,
    trailing_blank: bool = True,
    background_explorations: int = 0,
    background_commands: int = 0,
    word_key: str | None = None,
) -> None:
    """turn 完成标记：`✓ <轮换词> · Xs` / `✕ stopped|canceled|error · Xs`。

    live（adapter._end_turn）与回放（_on_turn_finished）共用一个渲染函数：
    ✓/✕ 与耗时在回放中与当时一致；成功词是装饰性轮换，每次渲染重新选取。
    `trailing_blank=False` 时不打尾部空行，只标记 blank-less 结尾，由下一个
    渲染方（pinned task panel、回放的用户块、末尾的 print_blank）供给间距。

    后台任务（子代理 / bash）还在跑时,这一轮的活并没有干完:成功路径改打中性的
    ◐ 并说明还剩什么,`✓ done` 会是谎话。失败/停止路径保留自己的 ✕ 与结局词——
    后台状态与这一轮怎么结束是两件事——只补上同一条子句。计数由会话在 turn
    结束时写进 TURN_FINISHED（D51），live 与回放读同一份；旧记录没有计数，
    回放就不打这条子句。
    """
    # Tool blocks no longer trail a blank; supply the gap when a turn ends
    # right after one (cancel/stop paths).
    if get_console().transcript is None:
        get_display().flush_transcript_gap()
    background = _background_clause(background_explorations, background_commands)
    line = Text()
    if outcome != "ok":
        # 结局按 D29 分色：`error` 走 danger，用户主动停下的 stopped/canceled 留
        # warning。三值同色会让「我停的」与「它炸了」不可分，而工具级失败早就用
        # danger 了——turn 级更轻就是把升级方向倒过来。着色只落在字形上，结局词
        # 维持 muted（`✓` 那条路径的词同样是 muted，字形承载结局是既有结构）。
        line.append(f"{GLYPHS['canceled']} ", style="danger" if outcome == "error" else "warning")
        line.append(outcome, style="muted")
        line.append(LABEL_SEP, style="muted")
    elif background:
        # No completion word: the glyph and the clause below say where it stands.
        line.append(f"{GLYPHS['running']} ", style="tool")
    else:
        line.append(f"{GLYPHS['done']} ", style="success")
        line.append(_choose_done_word(word_key), style="muted")
        line.append(LABEL_SEP, style="muted")
    # turn 级表面按整秒喂入（D16）：不足 1s 的 turn 也显示 `0s` 而非毫秒。
    line.append(format_turn_duration(duration_ms / 1000), style="muted")
    if background:
        line.append(LABEL_SEP, style="muted")
        line.append(background, style="muted")
    console = get_console()
    if console.transcript is not None:
        body = Group(Text(""), line) if get_display().owes_transcript_gap() else line
        console.transcript.finish_tail("status", (body,), {})
        get_display().note_transcript_text()
        return
    console.print(line, margin=False)
    if trailing_blank:
        console.print()
    else:
        get_display().note_transcript_text()


def _on_turn_finished(event: Event) -> None:
    # 只在回放路径到达这里：live 时 TerminalAdapter.on_event 拦截该事件、
    # 由 _end_turn 渲染（含 pinned task panel 的间距处理）。
    _flush_interrupted_read_calls()
    _flush_read_only_batch()
    get_display().hide()
    duration_ms = event.payload.get("duration_ms")
    # 不打尾部空行：回放中标记后面要么是自带前导空行的用户块，要么是
    # resume/rollback 打完 replay 后的 print_blank——打了就是双空行。
    print_turn_finished(
        int(duration_ms) if isinstance(duration_ms, (int, float)) else 0,
        str(event.payload.get("outcome") or "ok"),
        trailing_blank=False,
        # What was still running when the turn ended, as the session recorded
        # it (D51); older recordings have neither count and draw no clause.
        background_explorations=_recorded_count(event, "background_explorations"),
        background_commands=_recorded_count(event, "background_commands"),
        word_key=done_word_key(event),
    )


def _recorded_count(event: Event, key: str) -> int:
    value = event.payload.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0
