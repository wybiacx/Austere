import pytest

from austere.tui.markdown import split_committable_markdown, split_markdown_blocks


@pytest.mark.parametrize(
    ("text", "committed", "rest"),
    [
        pytest.param(
            "First paragraph.\n\nSecond in progress", "First paragraph.\n\n", "Second in progress", id="paragraph"
        ),
        pytest.param("# Heading\nbody\n\nTail", "# Heading\nbody\n\n", "Tail", id="atx-heading-with-block"),
        pytest.param(
            "```python\ndef f():\n\n    return 1\n```\n\nTail",
            "```python\ndef f():\n\n    return 1\n```\n\n",
            "Tail",
            id="closed-fence",
        ),
        pytest.param(
            "1. item title\n\n   continuation paragraph\n\n2. next item\n\n# Next\n",
            "1. item title\n\n   continuation paragraph\n\n2. next item\n\n",
            "# Next\n",
            id="loose-list-until-next-block",
        ),
        pytest.param(
            "| A | B |\n|---|---|\n| 1 | 2 |\n\nTail", "| A | B |\n|---|---|\n| 1 | 2 |\n\n", "Tail", id="table"
        ),
        pytest.param("> quoted\n> text\n\n---\n\nTail", "> quoted\n> text\n\n---\n\n", "Tail", id="blockquote"),
        pytest.param(
            "> quoted\nlazy continuation\n\nTail",
            "> quoted\nlazy continuation\n\n",
            "Tail",
            id="blockquote-lazy-continuation",
        ),
    ],
)
def test_split_commits_finished_blocks(text, committed, rest):
    result = split_committable_markdown(text)

    assert result is not None
    assert result.text == committed
    assert result.rest == rest


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("First paragraph still streaming", id="unfinished-paragraph"),
        pytest.param("# Heading\nbody", id="atx-heading-until-blank"),
        pytest.param("1. item title\n\n   continuation paragraph\n\n2. next item\n", id="open-loose-list"),
        pytest.param("| A | B |\n|---|---|\n| 1 | 2 |\n", id="table-without-terminator"),
    ],
)
def test_split_waits_for_open_block(text):
    assert split_committable_markdown(text) is None


def test_split_keeps_unclosed_fence_in_tail():
    result = split_committable_markdown("Intro.\n\n```python\ndef f():\n\n    return 1\n")

    assert result is not None
    assert result.text == "Intro.\n\n"
    assert result.rest.startswith("```python")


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
    from austere.tui.markdown import is_structural_block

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
