"""内联编辑器的文本模型（doc/tui_unification.md 阶段 11，I3/D26）。

这里断言的是「一次动作吃掉哪一段」，键位绑定在
`tests/tui/test_prompt_question_wizard.py`。移动与删除的边界一律由
`prompt_toolkit.Document` 定，所以用例挑的是**语义分界**（词 vs 空白分词、
行首行尾、越界钳位），而不是复刻库的正则。
"""

from __future__ import annotations

from austere.tui.controls.inline_editor import InlineEditor, PasteResult


def _editor(text: str, cursor: int | None = None) -> InlineEditor:
    return InlineEditor(text=text, cursor=len(text) if cursor is None else cursor)


def test_reset_loads_text_and_parks_the_cursor_at_the_end():
    editor = InlineEditor(text="stale", cursor=2)
    editor.reset("roll back")
    assert (editor.text, editor.cursor) == ("roll back", 9)


def test_char_moves_clamp_at_both_ends():
    editor = _editor("ab", 0)
    editor.move_char(-1)
    assert editor.cursor == 0
    editor.move_char(5)
    assert editor.cursor == 2


def test_line_start_and_end_jump_the_whole_line():
    editor = _editor("roll back first", 5)
    editor.move_line_start()
    assert editor.cursor == 0
    editor.move_line_end()
    assert editor.cursor == 15


def test_word_moves_land_on_word_boundaries():
    editor = _editor("roll back first")
    editor.move_word_left()
    assert editor.text[editor.cursor :] == "first"
    editor.move_word_left()
    assert editor.text[editor.cursor :] == "back first"
    editor.move_word_right()
    assert editor.text[: editor.cursor] == "roll back"


def test_word_moves_are_no_ops_at_the_edges():
    editor = _editor("word", 0)
    editor.move_word_left()
    assert editor.cursor == 0
    editor.cursor = 4
    editor.move_word_right()
    assert editor.cursor == 4


def test_delete_before_and_after_the_cursor():
    editor = _editor("abcd", 2)
    editor.delete_before_cursor()
    assert (editor.text, editor.cursor) == ("acd", 1)
    editor.delete_after_cursor()
    assert (editor.text, editor.cursor) == ("ad", 1)


def test_deletes_clamp_instead_of_wrapping_around():
    editor = _editor("ab", 0)
    editor.delete_before_cursor(count=5)
    assert (editor.text, editor.cursor) == ("ab", 0)
    editor.delete_after_cursor(count=5)
    assert editor.text == ""


def test_word_delete_before_uses_letter_boundaries_by_default():
    # `path/to` 里 `/` 不是字母数字，所以按词删只吃掉 `to`——与 readline 的
    # backward-kill-word 一致，Ctrl+W 那一档才连着 `/` 一起吃。
    editor = _editor("cd path/to")
    editor.delete_word_before()
    assert editor.text == "cd path/"


def test_word_delete_before_with_whitespace_only_eats_the_whole_token():
    editor = _editor("cd path/to")
    editor.delete_word_before(whitespace_only=True)
    assert editor.text == "cd "


def test_word_delete_before_falls_back_to_the_start_when_only_blanks_precede():
    # 光标前只剩空白时 `find_start_of_previous_word` 返回 None；兜底是删到开头，
    # 不是什么都不做（同 unix-word-rubout）。
    editor = _editor("   ", 3)
    editor.delete_word_before()
    assert (editor.text, editor.cursor) == ("", 0)


def test_word_delete_after_eats_forward():
    editor = _editor("roll back first", 5)
    editor.delete_word_after()
    assert editor.text == "roll  first"


def test_kill_to_line_end_and_start():
    editor = _editor("roll back", 4)
    editor.kill_to_line_end()
    assert (editor.text, editor.cursor) == ("roll", 4)
    editor.kill_to_line_start()
    assert (editor.text, editor.cursor) == ("", 0)


def test_insert_splices_at_the_cursor():
    editor = _editor("ad", 1)
    editor.insert("bc")
    assert (editor.text, editor.cursor) == ("abcd", 3)


def test_paste_without_line_breaks_lands_verbatim_and_reports_no_change():
    editor = _editor("")
    assert editor.insert_paste("roll back first") == PasteResult()
    assert editor.text == "roll back first"


def test_paste_collapses_line_breaks_and_reports_the_rewrite():
    # I3 的那条静默：`"a\nb".isprintable()` 是 False，旧实现整段丢弃且无反馈。
    # 现在内容不丢、布局不破，但改写过就必须说出来。
    editor = _editor("")
    assert editor.insert_paste("line one\r\nline two\tend") == PasteResult(collapsed=True)
    assert editor.text == "line one line two end"


def test_paste_reports_dropped_characters_separately_from_collapsing():
    # 两者分开报，否则调用方只能对着一段被删掉的控制字符说「已折成空格」。
    editor = _editor("")
    assert editor.insert_paste("a\x00b") == PasteResult(stripped=True)
    assert editor.text == "ab"


def test_paste_can_report_both_rewrites_at_once():
    editor = _editor("")
    assert editor.insert_paste("a\nb\x00c") == PasteResult(collapsed=True, stripped=True)
    assert editor.text == "a bc"


def test_paste_of_only_unprintables_inserts_nothing_and_still_reports():
    editor = _editor("keep")
    assert editor.insert_paste("\x00\x01") == PasteResult(stripped=True)
    assert editor.text == "keep"


def test_paste_of_an_empty_string_changes_nothing():
    editor = _editor("keep")
    assert editor.insert_paste("") == PasteResult()
    assert editor.text == "keep"
