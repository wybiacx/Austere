"""spinner 之上的两块瞬态浮层：只读批次 tally 与 web 活动行。

两者都与 display 的 `_mode` 正交（thinking/streaming 的 spinner 仍在下面转），
都不进 scrollback：批次提交成一行 2b、网络调用完成时留下自己的结果块。
"""

from __future__ import annotations

from austere.tui import messages
from austere.tui.console import OUTPUT_MARGIN_COLUMNS
from austere.tui.display import ReadBatchView, WebActivityView
from austere.tui.layout import LABEL_SEP, count_phrase, read_only_tally_noun_key, read_only_tally_verb
from austere.tui.live.animation import _pulse_bullet_fragment, _shimmer_fragments
from austere.tui.theme import GLYPHS


def _read_batch_rows(view: ReadBatchView, elapsed: float) -> list[list[tuple[str, str]]]:
    # Live overlay for an in-flight read-only batch, sitting above the spinner.
    # Up to four rows: the running "2b" tally (Read 6 files · Search 3 patterns ·
    # Git 2 commands) with a light sweeping across it, the latest ≤2 ops in
    # detail under a ⎿ branch, then a "+N more" footer for older ops already
    # folded into the tally. All carry the transcript margin so they align with
    # committed blocks. Ephemeral — replaced by a one-line 2b when the batch
    # commits.
    #
    # The tally row leads with a pulsing ● (same gutter as the web/bash live
    # tail): ● + space = OUTPUT_MARGIN_COLUMNS, so the tally text still lines up
    # with the ⎿-branched op rows below. The committed 2b keeps the plain margin
    # (no bullet) — the pulse signals "reads in flight", quiet history doesn't.
    margin = " " * OUTPUT_MARGIN_COLUMNS
    sep = LABEL_SEP
    branch = GLYPHS["sub_item"]
    tally = sep.join(
        f"{read_only_tally_verb(label, past=False)} {count_phrase(count, read_only_tally_noun_key(label))}"
        for label, count in view.summary
    )
    head_gutter = [_pulse_bullet_fragment(elapsed), ("", " ")]
    rows: list[list[tuple[str, str]]] = [[*head_gutter, *_shimmer_fragments(tally, elapsed)]]
    for op in view.recent:
        rows.append([("", margin), ("class:toolbar.status", f"{branch} {op}")])
    if view.overflow > 0:
        # Align under the ⎿-branched op text (branch glyph + space = 2 cells).
        more = messages.text("live.more", count=view.overflow)
        rows.append([("", margin), ("class:toolbar.status", f"  {more}")])
    return rows


def _web_activity_rows(view: WebActivityView, elapsed: float) -> list[list[tuple[str, str]]]:
    # Live overlay for an in-flight web_search/web_fetch: a pulsing ● (like the
    # bash live tail) plus the activity line drawn with the same left→right
    # shimmer as the read-only tally, signaling the network call is running. The
    # transcript later commits a solid green/red ● in the same gutter. Ephemeral.
    head_gutter = [_pulse_bullet_fragment(elapsed), ("", " ")]
    return [[*head_gutter, *_shimmer_fragments(view.label, elapsed)]]
