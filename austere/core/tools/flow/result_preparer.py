from __future__ import annotations

from dataclasses import asdict, replace
from typing import TYPE_CHECKING

from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.provider import OutputPersistenceKind
from austere.core.tools.contracts.result import OutputTruncation, PersistedToolOutput, ToolResult
from austere.core.tools.implementations.shell.runner import (
    OUTPUT_ENCODING_DATA_KEY,
    OUTPUT_ENCODING_HINT,
    SANDBOX_DENIAL_DATA_KEY,
    SANDBOX_DENIAL_HINT,
)

if TYPE_CHECKING:
    from austere.core.persistence.tool_outputs import ToolOutputStore


EXECUTION_CONTEXT_OUTPUT_LIMIT = 50_000


def _line_column_at_offset(text: str, offset: int) -> tuple[int, int]:
    prefix = text[:offset]
    line = prefix.count("\n") + 1
    last_newline = prefix.rfind("\n")
    column = offset - last_newline
    return line, column


def _truncated_execution_text(text: str, *, tool_name: str, path: str, line: int, column: int) -> str:
    visible = text[:EXECUTION_CONTEXT_OUTPUT_LIMIT]
    message = (
        f"[output truncated for context at {EXECUTION_CONTEXT_OUTPUT_LIMIT} chars, within line {line}, column {column}]"
    )
    if path:
        message += (
            f"\nFull {tool_name} output saved at: {path}"
            f"\nOutput was truncated around line {line}. "
            f"Continue with read_file from offset={line} using a limit appropriate to the task."
        )
    else:
        message += f"\nFull {tool_name} output could not be saved to a durable run output file."
    return f"{visible}\n{message}"


def _background_output_text(status: str, output: str) -> str:
    return f"status: {status}\noutput:\n{output}"


def _extract_web_fetch_visible_content(text: str) -> str:
    if "[Content]" not in text:
        return ""
    return text.split("[Content]", 1)[1].lstrip("\n")


def _tool_output_label(tool_name: str) -> str:
    label = tool_name.replace("_", "-").strip("-")
    if not label:
        label = "tool"
    if not label.endswith("-output"):
        label = f"{label}-output"
    return label


def _web_fetch_truncation_text(text: str, *, path: str, line: int) -> str:
    if path:
        message = (
            f"Full web_fetch content saved at: {path}"
            f"\nContent was truncated around line {line}. "
            f"Continue with read_file from offset={line} using a limit appropriate to the task."
        )
    else:
        message = "Full web_fetch content could not be saved to a durable run output file."
    return f"{text}\n\n[Truncation]\n{message}"


class ToolResultPreparer:
    def __init__(self, output_store: ToolOutputStore | None = None):
        self.output_store = output_store

    def prepare(
        self,
        invocation: ToolInvocation,
        result: ToolResult,
        *,
        invocation_id: str | None,
    ) -> tuple[ToolResult, ToolResult]:
        if result.full_display_diff is not None:
            stored, error = self._store_output(
                invocation, invocation_id, result.full_display_diff, label=f"{invocation.tool_name}-diff"
            )
            result = replace(
                result,
                full_display_diff=None,
                display_metadata={
                    **result.display_metadata,
                    "diff_output": {
                        "persisted": asdict(stored) if stored is not None else None,
                        "preview_truncated": True,
                        "persist_error": error or ("unavailable" if stored is None else ""),
                    },
                },
            )
        persistence_kind = invocation.output_handling.persistence
        if persistence_kind == OutputPersistenceKind.WEB_FETCH:
            return self._prepare_web_fetch_result(invocation, result, invocation_id=invocation_id)

        if persistence_kind == OutputPersistenceKind.BACKGROUND:
            return self._prepare_background_output_result(invocation, result, invocation_id=invocation_id)

        if persistence_kind != OutputPersistenceKind.FOREGROUND or len(result.text) <= EXECUTION_CONTEXT_OUTPUT_LIMIT:
            return result, result

        stored, persist_error = self._store_output(invocation, invocation_id, result.text)
        line, column = _line_column_at_offset(result.text, EXECUTION_CONTEXT_OUTPUT_LIMIT)
        output = replace(
            result.output,
            full_text=None,
            context_truncated=True,
            visible_output_chars=EXECUTION_CONTEXT_OUTPUT_LIMIT,
            persisted=stored,
            truncation=OutputTruncation(line=line, column=column, continue_read_offset=line),
            persist_error=persist_error,
        )
        visible_text = _truncated_execution_text(
            result.text,
            tool_name=invocation.tool_name,
            path=(stored.uri or stored.path) if stored is not None else "",
            line=line,
            column=column,
        )
        # A sandbox write-denial hint is appended at the END of the raw output,
        # so head-truncation would drop it exactly when the model most needs the
        # "this is the sandbox denying the write, use sandbox=false" guidance.
        # Re-append it after the truncation notice so it survives as visible
        # text for the model, and keep the machine-readable marker on the
        # JOURNAL projection so the persisted audit record stays truthful (the
        # context projection drops data as usual — the LLM projection never
        # reads it). Only the marker is preserved, not any other (large) data.
        journal_data = None
        if isinstance(result.data, dict) and result.data.get(SANDBOX_DENIAL_DATA_KEY) is True:
            visible_text = f"{visible_text}\n{SANDBOX_DENIAL_HINT}"
            journal_data = {SANDBOX_DENIAL_DATA_KEY: True}
        if isinstance(result.data, dict) and result.data.get(OUTPUT_ENCODING_DATA_KEY) is True:
            visible_text = f"{visible_text}\n{OUTPUT_ENCODING_HINT}"
            journal_data = {**(journal_data or {}), OUTPUT_ENCODING_DATA_KEY: True}
        context_result = replace(result, text=visible_text, data=None, output=output)
        journal_result = replace(result, text=visible_text, data=journal_data, output=output)
        return context_result, journal_result

    def _prepare_web_fetch_result(
        self,
        invocation: ToolInvocation,
        result: ToolResult,
        *,
        invocation_id: str | None,
    ) -> tuple[ToolResult, ToolResult]:
        metadata = result.display_metadata.get("web_fetch")
        if isinstance(metadata, dict):
            stored, persist_error = self._store_output(invocation, invocation_id, result.text)
            answer_uri = stored.uri if stored is not None else ""
            text = result.text
            output = replace(result.output, full_text=None, persisted=stored, persist_error=persist_error)
            if len(text) > EXECUTION_CONTEXT_OUTPUT_LIMIT:
                line, column = _line_column_at_offset(text, EXECUTION_CONTEXT_OUTPUT_LIMIT)
                output = replace(
                    output,
                    context_truncated=True,
                    visible_output_chars=EXECUTION_CONTEXT_OUTPUT_LIMIT,
                    truncation=OutputTruncation(line=line, column=column, continue_read_offset=line),
                )
                text = _truncated_execution_text(
                    text,
                    tool_name=invocation.tool_name,
                    path=(stored.uri or stored.path) if stored is not None else "",
                    line=line,
                    column=column,
                )
                # The source footer follows the answer, outside the visible
                # prefix for long answers. Keep attribution after truncation.
                source = metadata.get("final_url")
                if isinstance(source, str) and source:
                    text += f"\n\nSource: {source}"
            prepared = replace(
                result,
                text=text,
                data=None,
                output=output,
                display_metadata={
                    **result.display_metadata,
                    "web_fetch": {**metadata, "answer_uri": answer_uri, "persist_error": persist_error},
                },
            )
            return prepared, prepared
        # Older providers/results still carry the original Markdown truncation
        # contract. Keep it readable without treating it as a webpage cache.
        full_content = result.output.full_text
        content_truncated = result.output.source_truncated
        if not content_truncated or not isinstance(full_content, str):
            clean_result = replace(result, data=None, output=replace(result.output, full_text=None))
            return clean_result, clean_result

        stored, persist_error = self._store_output(invocation, invocation_id, full_content)
        line, column = _line_column_at_offset(full_content, len(_extract_web_fetch_visible_content(result.text)))
        output = replace(
            result.output,
            full_text=None,
            context_truncated=True,
            visible_output_chars=len(result.text),
            persisted=stored,
            truncation=OutputTruncation(line=line, column=column, continue_read_offset=line),
            persist_error=persist_error,
        )
        visible_text = _web_fetch_truncation_text(
            result.text,
            path=(stored.uri or stored.path) if stored is not None else "",
            line=line,
        )
        context_result = replace(result, text=visible_text, data=None, output=output)
        journal_result = replace(result, text=visible_text, data=None, output=output)
        return context_result, journal_result

    def _prepare_background_output_result(
        self,
        invocation: ToolInvocation,
        result: ToolResult,
        *,
        invocation_id: str | None,
    ) -> tuple[ToolResult, ToolResult]:
        output = result.output.full_text
        background_status = result.output.background_status
        if not isinstance(output, str) or not isinstance(background_status, str):
            return result, result

        if len(output) <= EXECUTION_CONTEXT_OUTPUT_LIMIT:
            clean_result = replace(result, output=replace(result.output, full_text=None))
            return clean_result, clean_result

        stored, persist_error = self._store_output(invocation, invocation_id, output)
        line, column = _line_column_at_offset(output, EXECUTION_CONTEXT_OUTPUT_LIMIT)
        result_output = replace(
            result.output,
            full_text=None,
            context_truncated=True,
            visible_output_chars=EXECUTION_CONTEXT_OUTPUT_LIMIT,
            persisted=stored,
            truncation=OutputTruncation(line=line, column=column, continue_read_offset=line),
            persist_error=persist_error,
        )
        visible_output = _truncated_execution_text(
            output,
            tool_name=invocation.tool_name,
            path=(stored.uri or stored.path) if stored is not None else "",
            line=line,
            column=column,
        )
        visible_text = _background_output_text(background_status, visible_output)
        journal_data = None
        if isinstance(result.data, dict) and result.data.get(OUTPUT_ENCODING_DATA_KEY) is True:
            visible_text = f"{visible_text}\n{OUTPUT_ENCODING_HINT}"
            journal_data = {OUTPUT_ENCODING_DATA_KEY: True}
        context_result = replace(result, text=visible_text, data=None, output=result_output)
        journal_result = replace(result, text=visible_text, data=journal_data, output=result_output)
        return context_result, journal_result

    def _store_output(
        self,
        invocation: ToolInvocation,
        invocation_id: str | None,
        text: str,
        *,
        label: str | None = None,
    ) -> tuple[PersistedToolOutput | None, str]:
        if self.output_store is None or not invocation_id:
            return None, ""
        try:
            stored = self.output_store.write_text(
                run_id=invocation.run_id,
                invocation_id=invocation_id,
                text=text,
                label=label or _tool_output_label(invocation.tool_name),
            )
        except Exception as exc:
            return None, str(exc)
        return (
            PersistedToolOutput(
                path=str(stored.path),
                uri=stored.uri,
                chars=stored.chars,
                sha256=stored.sha256,
            ),
            "",
        )
