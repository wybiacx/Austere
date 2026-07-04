from __future__ import annotations

from austere.tui.markdown_stream import split_committable_markdown, split_markdown_blocks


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


# ── split_markdown_blocks / is_structural_block ───────────────────────────────


def test_split_markdown_blocks_keeps_constructs_whole():
    text = "Intro paragraph.\n\n- item one\n\n  continuation\n\n- item two\n\n```py\ncode\n\nmore\n```\n\nTail."
    blocks = split_markdown_blocks(text)

    assert [block.strip().splitlines()[0] for block in blocks] == [
        "Intro paragraph.",
        "- item one",
        "```py",
        "Tail.",
    ]
    assert "item two" in blocks[1]  # loose list stays one block
    assert "more" in blocks[2]  # fence body (with blank line) stays one block


def test_split_markdown_blocks_returns_unterminated_tail():
    blocks = split_markdown_blocks("First paragraph.\n\nUnfinished tail")

    assert blocks == ["First paragraph.\n\n", "Unfinished tail"]


def test_split_markdown_blocks_skips_leading_blanks():
    assert split_markdown_blocks("\n\nOnly paragraph.\n") == ["Only paragraph.\n"]
    assert split_markdown_blocks("\n\n") == []


def test_is_structural_block_classification():
    from austere.tui.markdown_stream import is_structural_block

    assert not is_structural_block("Plain paragraph text.\n\n")
    assert not is_structural_block("")
    assert is_structural_block("## Heading\n")
    assert is_structural_block("- item\n")
    assert is_structural_block("1. item\n")
    assert is_structural_block("> quote\n")
    assert is_structural_block("```py\ncode\n```\n")
    assert is_structural_block("---\n")
    assert is_structural_block("| A | B |\n|---|---|\n")
    assert not is_structural_block("| not a table without separator |\n")
