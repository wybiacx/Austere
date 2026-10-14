from __future__ import annotations

import asyncio
import re
from collections.abc import Sequence

from austere.core.llm import ModelRouter
from austere.core.llm.attachment_resolution import resolve_artifact_images_for_llm
from austere.core.llm.messages import LLMMessage, TextBlock
from austere.core.llm.retry import generate_stream_with_retries
from austere.core.orchestration.node import NodeContext, NodeResult
from austere.core.prompts.catalog import COMPACT_TASK_MESSAGE
from austere.core.runtime.event import EventKind
from austere.core.runtime.step import Usage

# A chat reply or tool request must never replace the conversation's projection.
_SUMMARY_CORRECTION_MESSAGE = (
    "The compaction response was invalid. Summarize the preceding conversation "
    "instead of continuing its tasks. Do not call tools. Output ONLY a nonempty "
    "Markdown summary wrapped in <summary></summary> tags."
)


class SummaryComplianceError(RuntimeError):
    """Compactor produced no valid, tool-free summary, even after a retry.

    Carries the token usage of the failed attempts so the engine's failure
    step still accounts for what was actually consumed.
    """

    def __init__(self, message: str, *, usage: Usage | None = None):
        super().__init__(message)
        self.usage = usage or Usage()


class SummarizeNode:
    def __init__(
        self,
        id: str,
        model_router: ModelRouter,
        *,
        purpose: str = "compact",
        retry_delays: Sequence[float] | None = None,
    ):
        self.id = id
        self.model_router = model_router
        self.purpose = purpose
        self.retry_delays = retry_delays

    async def run(self, ctx: NodeContext) -> NodeResult:
        llm = await self.model_router.acquire(self.id, self.purpose)
        messages = resolve_artifact_images_for_llm(
            ctx.window.llm_messages,
            ctx.artifacts,
            capabilities=getattr(llm, "capabilities", None),
        )
        messages.append(LLMMessage(role="user", content=[TextBlock(COMPACT_TASK_MESSAGE)]))
        total_usage = Usage()

        async def generate(request):
            nonlocal total_usage
            content, usage, has_tool_calls = await self._generate(llm, request, ctx)
            total_usage = _add_usage(total_usage, Usage.from_dict(usage or {}))
            return None if has_tool_calls else _compliant_summary(content)

        try:
            summary = await generate(messages)
            if summary is None:
                ctx.emit(EventKind.LLM_RETRYING, {"reason": "summary_not_compliant"})
                # Do not replay invalid tool calls or a potentially huge bad reply.
                correction = LLMMessage(role="user", content=[TextBlock(_SUMMARY_CORRECTION_MESSAGE)])
                summary = await generate([*messages, correction])
            if summary is None:
                raise SummaryComplianceError(
                    "compaction failed: expected a <summary>-wrapped summary without tool calls; "
                    "the conversation was left unchanged — try again"
                )
        except (Exception, asyncio.CancelledError) as exc:
            exc.usage = total_usage
            raise

        message = LLMMessage(role="assistant", content=[TextBlock(summary)])
        return NodeResult(llm_messages=[message], usage=total_usage, output_text=summary, summary=summary)

    async def _generate(self, llm, messages: list[LLMMessage], ctx: NodeContext) -> tuple[str, dict | None, bool]:
        content = ""
        usage: dict | None = None
        has_tool_calls = False
        async for chunk in generate_stream_with_retries(
            lambda: llm.generate_stream(messages, ctx.window.llm_tools or None),
            on_retry=lambda payload: ctx.emit(EventKind.LLM_RETRYING, payload),
            delays=self.retry_delays,
        ):
            if chunk.delta_type == "text":
                content += chunk.text
            elif chunk.delta_type == "reasoning":
                ctx.emit(EventKind.THINKING_DELTA, {"text": chunk.text})
            elif chunk.delta_type == "tool_call":
                has_tool_calls = True
            elif chunk.delta_type == "done":
                usage = chunk.usage
                if chunk.message is not None:
                    has_tool_calls = has_tool_calls or bool(chunk.message.tool_calls)
            elif chunk.delta_type == "retry_reset":
                content = ""
                usage = None
                has_tool_calls = False
        return content, usage, has_tool_calls


def extract_summary_block(content: str) -> str | None:
    """Return the ``<summary>``-wrapped block when the reply IS that block.

    Anchored on purpose: a derailed reply can mention the tags ("please use
    <summary></summary> tags"), and an anywhere-match would extract that
    mention as a false compliance pass — an empty or garbage summary that
    silently no-ops the compaction (or loops the auto-compact gate). The
    entire code-fence-stripped reply must be the block; a valid summary
    behind a preamble just costs one corrective retry.
    """
    text = _strip_code_fence(content.strip())
    match = re.fullmatch(r"(?is)<summary(?:\s[^>]*)?>.*</summary>", text)
    return match.group(0) if match else None


def _compliant_summary(content: str) -> str | None:
    """Normalized summary text, or None when non-compliant or empty.

    An empty summary is non-compliance too: the engine's summary branch
    would skip it, leaving no summary in history and no completion flag —
    a silent no-op for a manual compaction and a retry loop for the auto-compact gate.
    """
    block = extract_summary_block(content)
    if block is None:
        return None
    summary = normalize_summary_content(block)
    return summary or None


def _add_usage(first: Usage, second: Usage) -> Usage:
    return Usage(
        prompt_tokens=first.prompt_tokens + second.prompt_tokens,
        completion_tokens=first.completion_tokens + second.completion_tokens,
        total_tokens=first.total_tokens + second.total_tokens,
        cache_hit_tokens=first.cache_hit_tokens + second.cache_hit_tokens,
        cache_miss_tokens=first.cache_miss_tokens + second.cache_miss_tokens,
        cache_write_tokens=first.cache_write_tokens + second.cache_write_tokens,
    )


def normalize_summary_content(content: str) -> str:
    """Strip the envelope without interpreting or rewriting the body."""
    summary = _strip_code_fence(content.strip())
    if not summary.lower().startswith("<summary"):
        return summary
    return _strip_outer_summary_tag(summary)


def _strip_code_fence(text: str) -> str:
    match = re.fullmatch(r"```(?:[A-Za-z0-9_-]+)?\s*\n(?P<body>.*)\n```", text, flags=re.DOTALL)
    return match.group("body").strip() if match else text


def _strip_outer_summary_tag(text: str) -> str:
    text = re.sub(r"(?is)^<summary(?:\s[^>]*)?>", "", text.strip(), count=1)
    text = re.sub(r"(?is)</summary>$", "", text.strip(), count=1)
    return text.strip()
