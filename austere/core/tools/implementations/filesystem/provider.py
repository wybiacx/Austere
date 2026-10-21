from __future__ import annotations

from collections.abc import Callable

from austere.core.resources import AustereResourceResolver
from austere.core.tools.contracts.provider import RiskLevel, ToolCategory
from austere.core.tools.implementations.filesystem.common import ripgrep_available
from austere.core.tools.implementations.filesystem.toolset import FilesystemToolset
from austere.core.tools.providers.local import LocalToolProvider

_PATH_DESCRIPTION = "Absolute path, workspace-relative path, or supported austere:// resource URI."


def _path_schema(target: str) -> dict[str, str]:
    return {
        "type": "string",
        "description": f"{_PATH_DESCRIPTION} Must refer to a {target.lower()}.",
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
    vision_capability: Callable[[], bool] | None = None,
) -> LocalToolProvider:
    toolset = FilesystemToolset(
        mode=mode,
        workspace=workspace,
        readonly_roots=readonly_roots,
        readonly_roots_provider=readonly_roots_provider,
        resource_resolver=resource_resolver,
        vision_capability=vision_capability,
    )
    provider = LocalToolProvider(provider_name="first_party")
    # The description follows the wiring, not just the runtime state: with no
    # vision gate injected (subagent runtimes, embedder opt-out) the image
    # branch can never open regardless of the active model, and advertising a
    # conditional the model cannot satisfy wastes a turn on a read that was
    # always going to return metadata.
    if vision_capability is None:
        read_file_image_clause = (
            " Image files (PNG/JPEG/GIF/WebP) return image metadata; this runtime cannot attach image content."
        )
    else:
        read_file_image_clause = (
            " Image files (PNG/JPEG/GIF/WebP) are returned as an image you"
            " can see when the active model has vision enabled, otherwise as image metadata."
        )
    provider.register(
        "read_file",
        "Read a file from the filesystem. Text files return cat -n style output with optional"
        " line offset and limit." + read_file_image_clause,
        {
            "type": "object",
            "properties": {
                "file_path": _path_schema("File"),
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
        resolve_risk=toolset.resolve_out_of_scope_risk,
        category=ToolCategory.FILESYSTEM,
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
                "no_default_exclude": {"type": "boolean"},
            },
        },
        toolset.find_files,
        risk=RiskLevel.READS_FS,
        resolve_risk=toolset.resolve_out_of_scope_risk,
        category=ToolCategory.FILESYSTEM,
    )
    provider.register(
        "list_directory",
        "List files and directories under a path.",
        {"type": "object", "properties": {"path": _path_schema("Directory"), "depth": {"type": "integer"}}},
        toolset.list_directory,
        risk=RiskLevel.READS_FS,
        resolve_risk=toolset.resolve_out_of_scope_risk,
        category=ToolCategory.FILESYSTEM,
    )
    if ripgrep_available():
        provider.register(
            "rg",
            "Search text files with ripgrep (respects .gitignore by default). Results are grouped by file:"
            " N: marks matches, N- marks context. Check visible limit and truncation warnings.",
            {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string"},
                    "path": _path_schema("File or directory"),
                    "glob": {"type": "string"},
                    "file_type": {"type": "string"},
                    "ignore_case": {"type": "boolean"},
                    "fixed_strings": {"type": "boolean"},
                    "max_matches": {"type": "integer"},
                    "context_lines": {"type": "integer"},
                    "max_depth": {"type": "integer"},
                    "no_ignore": {"type": "boolean"},
                    "hidden": {"type": "boolean"},
                },
                "required": ["pattern"],
            },
            toolset.ripgrep,
            risk=RiskLevel.READS_FS,
            resolve_risk=toolset.resolve_out_of_scope_risk,
            category=ToolCategory.FILESYSTEM,
        )
    else:
        provider.register(
            "grep",
            "Search text files for a regular expression. Results are grouped by file: N: marks matches,"
            " N- marks context. Binary files and files over 10MB are skipped; check visible skip, limit"
            " and truncation warnings before treating no matches as conclusive.",
            {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string"},
                    "path": _path_schema("File or directory"),
                    "include": {"type": "string"},
                    "exclude": {"type": "string"},
                    "ignore_case": {"type": "boolean"},
                    "literal": {"type": "boolean"},
                    "max_matches": {"type": "integer"},
                    "context_lines": {"type": "integer"},
                    "max_depth": {"type": "integer"},
                    "no_default_exclude": {"type": "boolean"},
                },
                "required": ["pattern"],
            },
            toolset.grep,
            risk=RiskLevel.READS_FS,
            resolve_risk=toolset.resolve_out_of_scope_risk,
            category=ToolCategory.FILESYSTEM,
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
        resolve_risk=toolset.resolve_out_of_scope_risk,
        category=ToolCategory.FILESYSTEM,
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
        resolve_risk=toolset.resolve_write_risk,
        preview=toolset.preview_write,
        preflight=toolset.preflight_write,
        category=ToolCategory.FILESYSTEM,
    )
    provider.register(
        "update_file",
        "Replace an exact string in an existing file and return a short summary of the change.",
        _string_replace_schema(),
        toolset.update_file,
        risk=RiskLevel.WRITES_FS,
        resolve_risk=toolset.resolve_write_risk,
        preview=toolset.preview_update,
        preflight=toolset.preflight_update,
        category=ToolCategory.FILESYSTEM,
    )
    return provider
