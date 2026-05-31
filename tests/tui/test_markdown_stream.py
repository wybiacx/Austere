from __future__ import annotations

from austere.tui.markdown_stream import split_committable_markdown


def test_split_commits_complete_paragraph_before_tail():
    result = split_committable_markdown("First paragraph.\n\nSecond in progress")

    assert result is not None
    assert result.text == "First paragraph.\n\n"
    assert result.rest == "Second in progress"


def test_split_waits_for_unfinished_paragraph():
    assert split_committable_markdown("First paragraph still streaming") is None


def test_split_keeps_atx_heading_with_following_text_until_blank():
    result = split_committable_markdown("# Heading\nbody")

    assert result is None


def test_split_commits_atx_heading_with_following_block():
    result = split_committable_markdown("# Heading\nbody\n\nTail")

    assert result is not None
    assert result.text == "# Heading\nbody\n\n"
    assert result.rest == "Tail"


def test_split_keeps_unclosed_fence_in_tail():
    result = split_committable_markdown("Intro.\n\n```python\ndef f():\n\n    return 1\n")

    assert result is not None
    assert result.text == "Intro.\n\n"
    assert result.rest.startswith("```python")


def test_split_commits_closed_fence():
    result = split_committable_markdown("```python\ndef f():\n\n    return 1\n```\n\nTail")

    assert result is not None
    assert result.text == "```python\ndef f():\n\n    return 1\n```\n\n"
    assert result.rest == "Tail"


def test_split_keeps_loose_list_until_following_block_starts():
    text = "1. item title\n\n   continuation paragraph\n\n2. next item\n\n# Next\n"
    result = split_committable_markdown(text)

    assert result is not None
    assert result.text == "1. item title\n\n   continuation paragraph\n\n2. next item\n\n"
    assert result.rest == "# Next\n"


def test_split_does_not_commit_open_loose_list():
    text = "1. item title\n\n   continuation paragraph\n\n2. next item\n"

    assert split_committable_markdown(text) is None


def test_split_commits_table_after_blank_line():
    text = "| A | B |\n|---|---|\n| 1 | 2 |\n\nTail"
    result = split_committable_markdown(text)

    assert result is not None
    assert result.text == "| A | B |\n|---|---|\n| 1 | 2 |\n\n"
    assert result.rest == "Tail"


def test_split_keeps_table_open_without_terminator():
    text = "| A | B |\n|---|---|\n| 1 | 2 |\n"

    assert split_committable_markdown(text) is None


def test_split_commits_blockquote_when_next_block_starts():
    text = "> quoted\n> text\n\n---\n\nTail"
    result = split_committable_markdown(text)

    assert result is not None
    assert result.text == "> quoted\n> text\n\n---\n\n"
    assert result.rest == "Tail"


def test_split_keeps_blockquote_lazy_continuation_together():
    text = "> quoted\nlazy continuation\n\nTail"
    result = split_committable_markdown(text)

    assert result is not None
    assert result.text == "> quoted\nlazy continuation\n\n"
    assert result.rest == "Tail"
