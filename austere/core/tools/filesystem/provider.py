from __future__ import annotations

from austere.core.tools.filesystem.toolset import FilesystemToolset
from austere.core.tools.providers.base import RiskLevel
from austere.core.tools.providers.local import LocalToolProvider

_UPDATE_FILE_SCHEMA = {
    "type": "object",
    "properties": {
        "path": {"type": "string"},
        "edits": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "old_text": {"type": "string"},
                    "new_text": {"type": "string"},
                    "expected_replacements": {"type": "integer"},
                },
                "required": ["old_text", "new_text"],
            },
        },
        "max_diff_chars": {"type": "integer"},
        "encoding": {"type": "string"},
    },
    "required": ["path", "edits"],
}


def build_filesystem_provider(*, mode: str, workspace: list[str]) -> LocalToolProvider:
    toolset = FilesystemToolset(mode=mode, workspace=workspace)
    provider = LocalToolProvider(provider_name="first_party")
    provider.register(
        "read_file",
        "Read a text file from the filesystem with optional line offset and limit.",
        {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "offset": {"type": "integer"},
                "limit": {"type": "integer"},
                "max_chars": {"type": "integer"},
                "encoding": {"type": "string"},
            },
            "required": ["path"],
        },
        toolset.read_file,
        risk=RiskLevel.READS_FS,
    )
    provider.register(
        "find_files",
        "Find files under a path using include/exclude glob filters.",
        {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "include": {"type": "string"},
                "exclude": {"type": "string"},
                "max_results": {"type": "integer"},
                "max_depth": {"type": "integer"},
                "include_dirs": {"type": "boolean"},
            },
        },
        toolset.find_files,
        risk=RiskLevel.READS_FS,
    )
    provider.register(
        "list_directory",
        "List files and directories under a path.",
        {"type": "object", "properties": {"path": {"type": "string"}, "depth": {"type": "integer"}}},
        toolset.list_directory,
        risk=RiskLevel.READS_FS,
    )
    provider.register(
        "grep",
        "Search text files for a regular expression.",
        {
            "type": "object",
            "properties": {
                "pattern": {"type": "string"},
                "path": {"type": "string"},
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
    )
    provider.register(
        "file_info",
        "Return metadata for a file or directory.",
        {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        toolset.file_info,
        risk=RiskLevel.READS_FS,
    )
    provider.register(
        "write_file",
        "Write content to a file on the filesystem.",
        {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
                "encoding": {"type": "string"},
            },
            "required": ["path", "content"],
        },
        toolset.write_file,
        risk=RiskLevel.WRITES_FS,
        preview=toolset.preview_write,
    )
    provider.register(
        "preview_update_file",
        "Preview exact text replacements for an existing file without writing.",
        _UPDATE_FILE_SCHEMA,
        toolset.preview_update_file,
        risk=RiskLevel.READS_FS,
    )
    provider.register(
        "update_file",
        "Update an existing file by applying exact text replacements and return a unified diff.",
        _UPDATE_FILE_SCHEMA,
        toolset.update_file,
        risk=RiskLevel.WRITES_FS,
        preview=toolset.preview_update,
        preflight=toolset.preflight_update,
    )
    return provider
