"""
First-party filesystem tool implementation.

Both tool modes scope paths to the --workspace directories; relative paths
resolve against the first workspace root. The OS-level sandbox in sandbox
mode applies to shell command execution, not to these in-process tools.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from austere.core.resources import AustereResourceResolver
from austere.core.tools.contracts.preview import ToolPreflight, ToolPreview
from austere.core.tools.contracts.provider import RiskLevel, RiskReason, RiskResolution
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.implementations.filesystem.paths import inspect_git_metadata_path, inspect_path_scope
from austere.core.tools.implementations.filesystem.reads import file_info, list_directory, read_file
from austere.core.tools.implementations.filesystem.search import find_files, grep, ripgrep
from austere.core.tools.implementations.filesystem.state import (
    _apply_config,
    _FilesystemState,
    _state_var,
)
from austere.core.tools.implementations.filesystem.state import (
    configure as configure,
)
from austere.core.tools.implementations.filesystem.writes import (
    preflight_update,
    preflight_write,
    preview_update,
    preview_write,
    update_file,
    write_file,
)

T = TypeVar("T")


class FilesystemToolset:
    """Bound first-party filesystem tools with per-provider state."""

    def __init__(
        self,
        *,
        mode: str = "sandbox",
        workspace: list[str] | None = None,
        readonly_roots: list[str] | None = None,
        readonly_roots_provider: Callable[[], list[str]] | None = None,
        resource_resolver: AustereResourceResolver | None = None,
        vision_capability: Callable[[], bool] | None = None,
    ) -> None:
        self._state = _FilesystemState()
        _apply_config(
            self._state,
            mode=mode,
            workspace=workspace,
            readonly_roots=readonly_roots,
            readonly_roots_provider=readonly_roots_provider,
            resource_resolver=resource_resolver,
            vision_capability=vision_capability,
        )

    def _call(self, func: Callable[..., T], *args, **kwargs) -> T:
        token = _state_var.set(self._state)
        try:
            return func(*args, **kwargs)
        finally:
            _state_var.reset(token)

    def resolve_out_of_scope_risk(self, arguments: dict[str, Any]) -> RiskResolution | None:
        """Escalate an out-of-scope (outside every workspace root) read or write
        to DANGEROUS so it needs manual approval; in-scope access falls back to
        the tool's static risk (None). Both reads and writes are gated: an
        out-of-scope read (READS_FS) would otherwise auto-approve in auto_edits
        and exfiltrate arbitrary files. Runs in the executor's risk-resolution step,
        outside the `_call` contextvar binding, so it checks this toolset's own
        state directly and never raises.

        NOTE: DANGEROUS is still auto-approved in the `auto` approval mode (like
        every non-USER_INPUT risk), so `auto` executes out-of-scope fs access
        without a prompt — consistent with `auto` meaning "trust everything"
        (bash can already write anywhere there). manual/auto_edits both
        require an explicit human approval for out-of-scope access.

        Write tools use `resolve_write_risk` instead, which adds a git-metadata
        check on top of this one."""
        target = self._risk_target(arguments)
        if target is None:
            return None
        in_scope, effective = inspect_path_scope(target, self._state)
        if in_scope:
            return None
        reason = RiskReason.OUTSIDE_WORKSPACE if effective else None
        return RiskResolution(RiskLevel.DANGEROUS, reason, effective or target)

    def resolve_write_risk(self, arguments: dict[str, Any]) -> RiskResolution | None:
        """Risk resolver for write_file/update_file: out-of-scope escalation
        plus DANGEROUS for targets inside git metadata (`.git` path segment).

        A first-party write into `.git` (hooks, config, refs) would otherwise
        auto-approve under auto_edits and plant code the HOST
        executes on the user's next git invocation — the same vector the shell
        sandbox closes at the OS layer. Sibling of (not a change to)
        `resolve_out_of_scope_risk` so reads of `.git/config` keep their static
        READS_FS risk. Mode-independent: filesystem tools never run inside the
        OS sandbox, and a `.git` write merits a human look in host mode too.
        `auto` still auto-approves, consistent with out-of-scope semantics."""
        risk = self.resolve_out_of_scope_risk(arguments)
        if risk is not None:
            return risk
        target = self._risk_target(arguments)
        if target is not None:
            metadata, effective = inspect_git_metadata_path(target, self._state)
            if metadata:
                reason = RiskReason.GIT_METADATA if effective else None
                return RiskResolution(RiskLevel.DANGEROUS, reason, effective or target)
        return None

    @staticmethod
    def _risk_target(arguments: dict[str, Any]) -> str | None:
        target = arguments.get("file_path")
        if not isinstance(target, str) or not target:
            target = arguments.get("path")
        if not isinstance(target, str) or not target:
            return None
        return target

    def find_files(
        self,
        path: str = ".",
        include: str = "*",
        exclude: str = "",
        max_results: int = 100,
        max_depth: int = 5,
        include_dirs: bool = False,
        no_default_exclude: bool = False,
    ) -> str:
        return self._call(
            find_files,
            path=path,
            include=include,
            exclude=exclude,
            max_results=max_results,
            max_depth=max_depth,
            include_dirs=include_dirs,
            no_default_exclude=no_default_exclude,
        )

    def read_file(self, file_path: str, offset: int = 0, limit: int = -1) -> str | ToolResult:
        return self._call(read_file, file_path=file_path, offset=offset, limit=limit)

    def write_file(self, file_path: str, content: str, encoding: str = "utf-8") -> str | ToolResult:
        return self._call(write_file, file_path=file_path, content=content, encoding=encoding)

    def update_file(
        self,
        file_path: str,
        old_string: str,
        new_string: str,
        replace_all: bool = False,
    ) -> str | ToolResult:
        return self._call(
            update_file,
            file_path=file_path,
            old_string=old_string,
            new_string=new_string,
            replace_all=replace_all,
        )

    def preview_update(
        self,
        file_path: str,
        old_string: str,
        new_string: str,
        replace_all: bool = False,
    ) -> ToolPreview:
        return self._call(
            preview_update,
            file_path=file_path,
            old_string=old_string,
            new_string=new_string,
            replace_all=replace_all,
        )

    def preflight_update(
        self,
        file_path: str,
        old_string: str,
        new_string: str,
        replace_all: bool = False,
    ) -> ToolPreflight:
        return self._call(
            preflight_update,
            file_path=file_path,
            old_string=old_string,
            new_string=new_string,
            replace_all=replace_all,
        )

    def preview_write(
        self,
        file_path: str,
        content: str,
        max_diff_chars: int = -1,
        encoding: str = "utf-8",
    ) -> ToolPreview:
        return self._call(
            preview_write,
            file_path=file_path,
            content=content,
            max_diff_chars=max_diff_chars,
            encoding=encoding,
        )

    def preflight_write(
        self,
        file_path: str,
        content: str,
        encoding: str = "utf-8",
    ) -> ToolPreflight:
        return self._call(preflight_write, file_path=file_path, content=content, encoding=encoding)

    def list_directory(self, path: str = ".", depth: int = 1) -> str:
        return self._call(list_directory, path=path, depth=depth)

    def grep(
        self,
        pattern: str,
        path: str = ".",
        include: str = "*",
        exclude: str = "",
        max_matches: int = 50,
        max_depth: int = 5,
        ignore_case: bool = False,
        literal: bool = False,
        context_lines: int = 0,
        no_default_exclude: bool = False,
    ) -> ToolResult:
        return self._call(
            grep,
            pattern=pattern,
            path=path,
            include=include,
            exclude=exclude,
            max_matches=max_matches,
            max_depth=max_depth,
            ignore_case=ignore_case,
            literal=literal,
            context_lines=context_lines,
            no_default_exclude=no_default_exclude,
        )

    def ripgrep(
        self,
        pattern: str,
        path: str = ".",
        glob: str = "",
        file_type: str = "",
        max_matches: int = 50,
        max_depth: int = 5,
        ignore_case: bool = False,
        fixed_strings: bool = False,
        context_lines: int = 0,
        no_ignore: bool = False,
        hidden: bool = True,
    ) -> ToolResult:
        return self._call(
            ripgrep,
            pattern=pattern,
            path=path,
            glob=glob,
            file_type=file_type,
            max_matches=max_matches,
            max_depth=max_depth,
            ignore_case=ignore_case,
            fixed_strings=fixed_strings,
            context_lines=context_lines,
            no_ignore=no_ignore,
            hidden=hidden,
        )

    def file_info(self, file_path: str) -> str:
        return self._call(file_info, file_path=file_path)
