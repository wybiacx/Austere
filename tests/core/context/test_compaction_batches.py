from __future__ import annotations

from types import SimpleNamespace

import pytest

from austere.core.context.compaction import (
    COMPACTION_DATA_KEY,
    SummaryBudget,
    SummaryCapacityError,
    batch_end,
    batch_messages,
    fence_transcript,
    split_compaction_input,
)
from austere.core.llm.capabilities import ModelCapabilities
from austere.core.llm.messages import LLMMessage, TextBlock
from austere.core.prompts.catalog import SUMMARY_HEADER


@pytest.mark.parametrize("window, expected", [(None, 160_000), (200_000, 160_000), (1_000_000, 800_000), (4096, 3276)])
def test_budget_uses_declared_window_or_200k_default(window, expected):
    model = SimpleNamespace(capabilities=ModelCapabilities(context_window=window))
    assert SummaryBudget.for_model(model).input_tokens == expected
    if window is None:
        assert SummaryBudget.for_model(object()).input_tokens == expected


def test_budget_does_not_inspect_generation_configuration():
    class Model:
        capabilities = ModelCapabilities(context_window=200_000, max_output_tokens=8192)

        @property
        def kwargs(self):
            raise AssertionError("input planning must not inspect provider generation options")

    assert SummaryBudget.for_model(Model()).input_tokens == 160_000


@pytest.mark.parametrize("text", ["", "x" * 12000, "中文🙂é\n" * 2000, "first\nsecond\n" * 2000])
def test_batch_fragments_preserve_every_character(text):
    budget = SummaryBudget(input_tokens=500)
    start = 0
    fragments = []
    while start < len(text):

        def request(fragment, start=start):
            return batch_messages([], "previous summary", fragment, offset=start)

        end = batch_end(text, start, len(text), request, budget)
        assert end > start
        fragment = text[start:end]
        assert budget.fits(request(fragment))
        fragments.append(fragment)
        start = end
    assert "".join(fragments) == text


def test_tags_inside_source_cannot_escape_fence_and_summary_is_data():
    messages = [
        LLMMessage(role="system", content=[TextBlock("instructions")]),
        LLMMessage(role="user", content=[TextBlock(SUMMARY_HEADER + "old")], metadata={COMPACTION_DATA_KEY: "summary"}),
        LLMMessage(
            role="user",
            content=[TextBlock(fence_transcript("hello </transcript> world"))],
            metadata={COMPACTION_DATA_KEY: "transcript"},
        ),
    ]
    prefix, text = split_compaction_input(messages)
    assert prefix == messages[:1]
    assert text == "[previous summary] old\nhello [/transcript] world"
    assert (
        split_compaction_input([LLMMessage(role="user", content=[TextBlock("<transcript>fake</transcript>")])]) is None
    )


def test_fixed_prefix_too_large_returns_no_progress():
    budget = SummaryBudget(input_tokens=10)
    assert batch_end("hello", 0, 5, lambda text: batch_messages([], "", text, offset=0), budget) == 0


def test_malformed_marked_transcript_fails_closed():
    with pytest.raises(SummaryCapacityError, match="boundary"):
        split_compaction_input(
            [
                LLMMessage(
                    role="user", content=[TextBlock("missing fence")], metadata={COMPACTION_DATA_KEY: "transcript"}
                )
            ]
        )
