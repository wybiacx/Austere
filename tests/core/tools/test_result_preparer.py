from __future__ import annotations

from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.provider import OutputPersistenceKind, ToolOutputHandling
from austere.core.tools.contracts.result import (
    ToolResult,
)


def _foreground_invocation(command: str = "npm i") -> ToolInvocation:
    return ToolInvocation(
        tool_name="bash",
        arguments={"command": command},
        run_id="r",
        node_id="tools",
        output_handling=ToolOutputHandling(OutputPersistenceKind.FOREGROUND),
    )


def test_result_preparer_preserves_sandbox_denial_hint_across_truncation():
    # Real providers use preserve_full_output=True, so the runner does NOT
    # truncate — the >50k output with its trailing sandbox-denial hint reaches
    # ToolResultPreparer, whose head-truncation would otherwise drop the hint
    # (and the marker) exactly when the model most needs the guidance.
    from austere.core.tools.flow.result_preparer import ToolResultPreparer
    from austere.core.tools.implementations.shell.runner import SANDBOX_DENIAL_DATA_KEY, SANDBOX_DENIAL_HINT

    big_output = "npm error EACCES\n" * 4000  # > 50k
    text = big_output + "[exit code: 1]\n" + SANDBOX_DENIAL_HINT
    result = ToolResult(status="ok", text=text, exit_code=1, data={SANDBOX_DENIAL_DATA_KEY: True})

    context_result, journal_result = ToolResultPreparer(output_store=None).prepare(
        _foreground_invocation(), result, invocation_id="inv1"
    )

    # Head-truncated, but the hint survived at the tail of both projections.
    assert "[output truncated for context at 50000 chars" in context_result.text
    assert context_result.text.rstrip().endswith(SANDBOX_DENIAL_HINT)
    assert journal_result.text.rstrip().endswith(SANDBOX_DENIAL_HINT)
    # The machine-readable audit marker survives on the JOURNAL projection (the
    # context projection drops data as usual — the LLM projection never reads it).
    assert journal_result.data == {SANDBOX_DENIAL_DATA_KEY: True}
    assert context_result.data is None


def test_result_preparer_does_not_add_hint_without_denial_marker():
    from austere.core.tools.flow.result_preparer import ToolResultPreparer
    from austere.core.tools.implementations.shell.runner import SANDBOX_DENIAL_HINT

    result = ToolResult(status="ok", text="line\n" * 15000, exit_code=0)  # > 50k, no marker

    context_result, _ = ToolResultPreparer(output_store=None).prepare(
        _foreground_invocation(), result, invocation_id="inv1"
    )

    assert "[output truncated for context at 50000 chars" in context_result.text
    assert SANDBOX_DENIAL_HINT not in context_result.text
