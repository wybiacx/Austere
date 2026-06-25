from __future__ import annotations

from collections.abc import Callable

from austere.core.resources import AustereResourceResolver
from austere.core.tools.contracts.metadata import TOOL_CATEGORY
from austere.core.tools.contracts.provider import RiskLevel
from austere.core.tools.implementations.filesystem.toolset import FilesystemToolset
from austere.core.tools.providers.local import LocalToolProvider

_CATEGORY_METADATA = {TOOL_CATEGORY: "filesystem"}


def _path_schema(target: str) -> dict[str, str]:
    return {
        "type": "string",
        "description": f"Absolute path to the {target.lower()}, or a supported austere:// resource URI.",
    }


def _string_replace_schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "file_path": _path_schema("File"),
            "old_string": {"type": "string", "description": "Exact substring to replace."},
            "new_string": {"type": "string", "description": "Replacement text."},
            "replace_all": {
                "type": "boolean",
                "description": ("Replace all occurrences. Default false — multiple matches are an error."),
            },
        },
        "required": ["file_path", "old_string", "new_string"],
    }


def build_filesystem_provider(
    *,
    mode: str,
    workspace: list[str],
    readonly_roots: list[str] | None = None,
    readonly_roots_provider: Callable[[], list[str]] | None = None,
    resource_resolver: AustereResourceResolver | None = None,
) -> LocalToolProvider:
    toolset = FilesystemToolset(
        mode=mode,
        workspace=workspace,
        readonly_roots=readonly_roots,
        readonly_roots_provider=readonly_roots_provider,
        resource_resolver=resource_resolver,
    )
    provider = LocalToolProvider(provider_name="first_party")
    provider.register(
        "read_file",
        "Read a text file from the filesystem with optional line offset and limit. Returns cat -n style output.",
        {
            "type": "object",
            "properties": {
                "file_path": {
                    "type": "string",
                    "description": "Absolute path to the file, or a supported austere:// resource URI.",
                },
                "offset": {
                    "type": "integer",
                    "description": ("1-based line number to start from. 0 means from the beginning."),
                },
                "limit": {
                    "type": "integer",
                    "description": "Max lines to return. -1 means all lines.",
                },
            },
            "required": ["file_path"],
        },
        toolset.read_file,
        risk=RiskLevel.READS_FS,
        metadata=_CATEGORY_METADATA,
    )
    provider.register(
        "find_files",
        "Find files under a path using include/exclude glob filters.",
        {
            "type": "object",
            "properties": {
                "path": _path_schema("File or directory"),
                "include": {"type": "string"},
                "exclude": {"type": "string"},
                "max_results": {"type": "integer"},
                "max_depth": {"type": "integer"},
                "include_dirs": {"type": "boolean"},
            },
        },
        toolset.find_files,
        risk=RiskLevel.READS_FS,
        metadata=_CATEGORY_METADATA,
    )
    provider.register(
        "list_directory",
        "List files and directories under a path.",
        {"type": "object", "properties": {"path": _path_schema("Directory"), "depth": {"type": "integer"}}},
        toolset.list_directory,
        risk=RiskLevel.READS_FS,
        metadata=_CATEGORY_METADATA,
    )
    provider.register(
        "grep",
        "Search text files for a regular expression.",
        {
            "type": "object",
            "properties": {
                "pattern": {"type": "string"},
                "path": _path_schema("File or directory"),
                "include": {"type": "string"},
                "exclude": {"type": "string"},
                "ignore_case": {"type": "boolean"},
                "max_matches": {"type": "integer"},
                "context_lines": {"type": "integer"},
                "max_depth": {"type": "integer"},
            },
            "required": ["pattern"],
        },
        toolset.grep,
        risk=RiskLevel.READS_FS,
        metadata=_CATEGORY_METADATA,
    )
    provider.register(
        "file_info",
        "Return metadata for a file or directory.",
        {
            "type": "object",
            "properties": {"file_path": _path_schema("File or directory")},
            "required": ["file_path"],
        },
        toolset.file_info,
        risk=RiskLevel.READS_FS,
        metadata=_CATEGORY_METADATA,
    )
    provider.register(
        "write_file",
        "Write content to a file on the filesystem.",
        {
            "type": "object",
            "properties": {
                "file_path": _path_schema("File"),
                "content": {"type": "string"},
                "encoding": {"type": "string"},
            },
            "required": ["file_path", "content"],
        },
        toolset.write_file,
        risk=RiskLevel.WRITES_FS,
        preview=toolset.preview_write,
        preflight=toolset.preflight_write,
        metadata=_CATEGORY_METADATA,
    )
    provider.register(
        "preview_update_file",
        "Preview an exact string replacement in an existing file without writing.",
        _string_replace_schema(),
        toolset.preview_update_file,
        risk=RiskLevel.READS_FS,
        metadata=_CATEGORY_METADATA,
    )
    provider.register(
        "update_file",
        "Replace an exact string in an existing file and return a unified diff.",
        _string_replace_schema(),
        toolset.update_file,
        risk=RiskLevel.WRITES_FS,
        preview=toolset.preview_update,
        preflight=toolset.preflight_update,
        metadata=_CATEGORY_METADATA,
    )
    return provider
