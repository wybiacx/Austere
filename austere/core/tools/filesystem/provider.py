from __future__ import annotations

from austere.core.tools.filesystem.toolset import FilesystemToolset
from austere.core.tools.providers.base import RiskLevel
from austere.core.tools.providers.local import LocalToolProvider


def _path_schema(mode: str, target: str) -> dict[str, str]:
    if mode == "host":
        description = (
            f"{target} path relative to the current workspace, or an absolute path under any workspace root. "
            "Use . for the current workspace."
        )
    else:
        description = f"{target} path relative to the isolated tool root. Use . for the isolated tool root."
    return {"type": "string", "description": description}


def _update_file_schema(mode: str) -> dict:
    return {
        "type": "object",
        "properties": {
            "path": _path_schema(mode, "File"),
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
                "path": _path_schema(mode, "File"),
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
                "path": _path_schema(mode, "File or directory"),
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
        {"type": "object", "properties": {"path": _path_schema(mode, "Directory"), "depth": {"type": "integer"}}},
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
                "path": _path_schema(mode, "File or directory"),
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
        {"type": "object", "properties": {"path": _path_schema(mode, "File or directory")}, "required": ["path"]},
        toolset.file_info,
        risk=RiskLevel.READS_FS,
    )
    provider.register(
        "write_file",
        "Write content to a file on the filesystem.",
        {
            "type": "object",
            "properties": {
                "path": _path_schema(mode, "File"),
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
        _update_file_schema(mode),
        toolset.preview_update_file,
        risk=RiskLevel.READS_FS,
    )
    provider.register(
        "update_file",
        "Update an existing file by applying exact text replacements and return a unified diff.",
        _update_file_schema(mode),
        toolset.update_file,
        risk=RiskLevel.WRITES_FS,
        preview=toolset.preview_update,
        preflight=toolset.preflight_update,
    )
    return provider
