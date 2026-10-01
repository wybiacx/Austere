"""Read-only, run-scoped slices of already-persisted tool output."""

from __future__ import annotations

import codecs
from dataclasses import dataclass
from urllib.parse import urlparse

from austere.core.persistence.subagent_outputs import SubagentOutputStore
from austere.core.persistence.tool_outputs import ToolOutputStore

OUTPUT_PAGE_BYTES = 64 * 1024


@dataclass(frozen=True)
class ToolOutputReference:
    run_id: str
    uri: str


@dataclass(frozen=True)
class ToolOutputPage:
    text: str = ""
    next_offset: int | None = None
    error: str = ""


def read_output_page(
    store: ToolOutputStore | None,
    current_run_id: str,
    reference: ToolOutputReference,
    offset: int = 0,
    *,
    subagent_store: SubagentOutputStore | None = None,
) -> ToolOutputPage:
    if current_run_id != reference.run_id:
        return ToolOutputPage(error="wrong_run")
    if not isinstance(reference.uri, str) or not isinstance(offset, int) or offset < 0:
        return ToolOutputPage(error="invalid_reference")
    try:
        uri = urlparse(reference.uri)
        if (
            uri.scheme != "austere"
            or uri.netloc not in {"tool-output", "subagent"}
            or uri.query
            or uri.fragment
            or uri.params
        ):
            return ToolOutputPage(error="invalid_reference")
        source_store = subagent_store if uri.netloc == "subagent" else store
        if source_store is None:
            return ToolOutputPage(error="unavailable")
        path = source_store.resolve_output_path(reference.run_id, uri.path.removeprefix("/"))
        with path.open("rb") as source:
            source.seek(offset)
            raw = source.read(OUTPUT_PAGE_BYTES)
            eof = not source.read(1)
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        text = decoder.decode(raw, final=eof)
        pending, _ = decoder.getstate()
        return ToolOutputPage(text, None if eof else offset + len(raw) - len(pending))
    except FileNotFoundError:
        return ToolOutputPage(error="missing")
    except ValueError:
        return ToolOutputPage(error="invalid_reference")
    except OSError:
        return ToolOutputPage(error="read_error")
