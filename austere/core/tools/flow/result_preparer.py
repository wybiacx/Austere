from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from austere.core.tools.contracts import metadata as tool_metadata
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.result import ToolResult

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
        f"[output truncated for context at {EXECUTION_CONTEXT_OUTPUT_LIMIT} chars, "
        f"within line {line}, column {column}]"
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
        persistence_kind = invocation.metadata.get(tool_metadata.OUTPUT_PERSISTENCE_KIND)
        if persistence_kind == tool_metadata.OUTPUT_PERSISTENCE_WEB_FETCH:
            return self._prepare_web_fetch_result(invocation, result, invocation_id=invocation_id)

        if persistence_kind == tool_metadata.OUTPUT_PERSISTENCE_BACKGROUND:
            return self._prepare_background_output_result(invocation, result, invocation_id=invocation_id)

        if (
            persistence_kind != tool_metadata.OUTPUT_PERSISTENCE_FOREGROUND
            or len(result.text) <= EXECUTION_CONTEXT_OUTPUT_LIMIT
        ):
            return result, result

        metadata: dict[str, Any] = {
            **result.metadata,
            tool_metadata.OUTPUT_TRUNCATED_FOR_CONTEXT: True,
            tool_metadata.VISIBLE_OUTPUT_CHARS: EXECUTION_CONTEXT_OUTPUT_LIMIT,
        }
        stored_path, stored_uri = self._store_output(invocation, invocation_id, result.text, metadata)
        line, column = _line_column_at_offset(result.text, EXECUTION_CONTEXT_OUTPUT_LIMIT)
        metadata.update(
            {
                tool_metadata.TRUNCATION_LINE: line,
                tool_metadata.TRUNCATION_COLUMN: column,
                tool_metadata.CONTINUE_READ_OFFSET: line,
            }
        )
        visible_text = _truncated_execution_text(
            result.text,
            tool_name=invocation.tool_name,
            path=stored_uri or stored_path,
            line=line,
            column=column,
        )
        context_result = replace(result, text=visible_text, data=None, metadata=metadata)
        journal_result = replace(result, text=visible_text, data=None, metadata=metadata)
        return context_result, journal_result

    def _prepare_web_fetch_result(
        self,
        invocation: ToolInvocation,
        result: ToolResult,
        *,
        invocation_id: str | None,
    ) -> tuple[ToolResult, ToolResult]:
        full_content = result.metadata.get(tool_metadata.WEB_FETCH_FULL_CONTENT)
        content_truncated = result.metadata.get(tool_metadata.WEB_FETCH_CONTENT_TRUNCATED) is True
        metadata = {
            key: value
            for key, value in result.metadata.items()
            if key not in {tool_metadata.WEB_FETCH_FULL_CONTENT, tool_metadata.WEB_FETCH_CONTENT_TRUNCATED}
        }
        if not content_truncated or not isinstance(full_content, str):
            clean_result = replace(result, data=None, metadata=metadata)
            return clean_result, clean_result

        metadata.update(
            {
                tool_metadata.OUTPUT_TRUNCATED_FOR_CONTEXT: True,
                tool_metadata.VISIBLE_OUTPUT_CHARS: len(result.text),
            }
        )
        stored_path, stored_uri = self._store_output(invocation, invocation_id, full_content, metadata)
        line, column = _line_column_at_offset(full_content, len(_extract_web_fetch_visible_content(result.text)))
        metadata.update(
            {
                tool_metadata.TRUNCATION_LINE: line,
                tool_metadata.TRUNCATION_COLUMN: column,
                tool_metadata.CONTINUE_READ_OFFSET: line,
            }
        )
        visible_text = _web_fetch_truncation_text(result.text, path=stored_uri or stored_path, line=line)
        context_result = replace(result, text=visible_text, data=None, metadata=metadata)
        journal_result = replace(result, text=visible_text, data=None, metadata=metadata)
        return context_result, journal_result

    def _prepare_background_output_result(
        self,
        invocation: ToolInvocation,
        result: ToolResult,
        *,
        invocation_id: str | None,
    ) -> tuple[ToolResult, ToolResult]:
        output = result.metadata.get(tool_metadata.EXECUTION_OUTPUT)
        background_status = result.metadata.get(tool_metadata.BACKGROUND_STATUS)
        if not isinstance(output, str) or not isinstance(background_status, str):
            return result, result

        metadata = {key: value for key, value in result.metadata.items() if key != tool_metadata.EXECUTION_OUTPUT}
        if len(output) <= EXECUTION_CONTEXT_OUTPUT_LIMIT:
            clean_result = replace(result, metadata=metadata)
            return clean_result, clean_result

        metadata.update(
            {
                tool_metadata.OUTPUT_TRUNCATED_FOR_CONTEXT: True,
                tool_metadata.VISIBLE_OUTPUT_CHARS: EXECUTION_CONTEXT_OUTPUT_LIMIT,
            }
        )
        stored_path, stored_uri = self._store_output(invocation, invocation_id, output, metadata)
        line, column = _line_column_at_offset(output, EXECUTION_CONTEXT_OUTPUT_LIMIT)
        metadata.update(
            {
                tool_metadata.TRUNCATION_LINE: line,
                tool_metadata.TRUNCATION_COLUMN: column,
                tool_metadata.CONTINUE_READ_OFFSET: line,
            }
        )
        visible_output = _truncated_execution_text(
            output,
            tool_name=invocation.tool_name,
            path=stored_uri or stored_path,
            line=line,
            column=column,
        )
        visible_text = _background_output_text(background_status, visible_output)
        context_result = replace(result, text=visible_text, data=None, metadata=metadata)
        journal_result = replace(result, text=visible_text, data=None, metadata=metadata)
        return context_result, journal_result

    def _store_output(
        self,
        invocation: ToolInvocation,
        invocation_id: str | None,
        text: str,
        metadata: dict[str, Any],
    ) -> tuple[str, str]:
        if self.output_store is None or not invocation_id:
            return "", ""
        try:
            stored = self.output_store.write_text(
                run_id=invocation.run_id,
                invocation_id=invocation_id,
                text=text,
                label=_tool_output_label(invocation.tool_name),
            )
        except Exception as exc:
            metadata[tool_metadata.FULL_OUTPUT_PERSIST_ERROR] = str(exc)
            return "", ""
        stored_path = str(stored.path)
        stored_uri = stored.uri
        metadata.update(
            {
                tool_metadata.FULL_OUTPUT_URI: stored_uri,
                tool_metadata.FULL_OUTPUT_PATH: stored_path,
                tool_metadata.FULL_OUTPUT_CHARS: stored.chars,
                tool_metadata.FULL_OUTPUT_SHA256: stored.sha256,
            }
        )
        return stored_path, stored_uri
