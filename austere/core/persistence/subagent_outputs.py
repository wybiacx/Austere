from __future__ import annotations

import os
import re
import tempfile
from contextlib import suppress
from pathlib import Path

from austere.core.persistence.store import validate_run_id

SUBAGENT_URI_PREFIX = "austere://subagent/"
_SUBAGENT_NAME_RE = re.compile(r"[a-z0-9_-]+\.md")
_MAX_SUBAGENT_NAME_LENGTH = 64


def subagent_uri(task_id: str) -> str:
    return f"{SUBAGENT_URI_PREFIX}{normalize_subagent_output_name(task_id)}"


def normalize_subagent_output_name(name: str) -> str:
    """Validate an (untrusted, possibly URI-supplied) subagent answer name.

    Task ids are runtime-generated lowercase hex, but the resource handler
    parses model-supplied URIs, so the same rules apply on the way in:
    basename only, no null bytes, charset ``[a-z0-9_-]``, the ``.md``
    extension appended when missing, and a total length cap. Raises
    ``ValueError`` otherwise.
    """

    name = (name or "").strip()
    if not name:
        raise ValueError("subagent output name must be non-empty")
    if "\x00" in name:
        raise ValueError("subagent output name must not contain null bytes")
    if "/" in name or "\\" in name:
        raise ValueError("subagent output name must be a basename")
    if not name.endswith(".md"):
        name = f"{name}.md"
    if len(name) > _MAX_SUBAGENT_NAME_LENGTH:
        raise ValueError(f"subagent output name exceeds {_MAX_SUBAGENT_NAME_LENGTH} characters: {name!r}")
    if _SUBAGENT_NAME_RE.fullmatch(name) is None:
        raise ValueError(f"invalid subagent output name: {name!r} (use lowercase letters, digits, '_', '-')")
    return name


class SubagentOutputStore:
    """Per-run subagent answer storage backing ``austere://subagent/``.

    Completed subagent answers land as ``<task-id>.md`` under
    ``<runs_root>/<run_id>/subagents/``. With a ``None`` root (in-memory run
    stores keep run data off disk) the store lazily materializes a temp
    directory on first write; like the plan-file store's fallback root it is
    not removed at close — the OS reclaims it with the rest of the temp dir.
    Writes happen only on the explore tool's completion paths — the
    background registry's finish and the sync return; the resource handler
    exposes the files read-only, so the URI a completion notification hands
    to the model can never be rewritten by a tool call.
    """

    def __init__(self, runs_root: Path | str | None) -> None:
        self._runs_root = Path(runs_root).expanduser().resolve(strict=False) if runs_root is not None else None
        self._fallback_root: Path | None = None

    def output_dir(self, run_id: str) -> Path:
        validate_run_id(run_id)
        root = self._root()
        run_dir = (root / run_id).resolve(strict=False)
        try:
            run_dir.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"invalid run id: {run_id!r}") from exc
        return run_dir / "subagents"

    def output_path(self, run_id: str, name: str) -> Path:
        return self.output_dir(run_id) / normalize_subagent_output_name(name)

    def resolve_output_path(self, run_id: str, name: str) -> Path:
        validate_run_id(run_id)
        name = normalize_subagent_output_name(name)
        if self._runs_root is None and self._fallback_root is None:
            raise FileNotFoundError(name)
        # Only the configured root is canonical: resolving either child directory
        # would let a symlink move the containment boundary to another run.
        directory = self._root() / run_id / "subagents"
        path = (directory / name).resolve(strict=False)
        try:
            path.relative_to(directory)
        except ValueError as exc:
            raise ValueError("subagent output escapes its run directory") from exc
        return path

    def list_names(self, run_id: str) -> list[str]:
        if self._runs_root is None and self._fallback_root is None:
            validate_run_id(run_id)
            return []
        output_dir = self.output_dir(run_id)
        if not output_dir.is_dir():
            return []
        return sorted(path.name for path in output_dir.iterdir() if path.is_file() and path.suffix == ".md")

    def read_text(self, run_id: str, name: str) -> str | None:
        if self._runs_root is None and self._fallback_root is None:
            # Nothing was ever written; don't materialize the temp root for a read.
            validate_run_id(run_id)
            normalize_subagent_output_name(name)
            return None
        path = self.output_path(run_id, name)
        if not path.is_file():
            return None
        return path.read_text(encoding="utf-8")

    def exists(self, run_id: str, name: str) -> bool:
        """Existence check without the read: answers are sub-run sized, and
        the completion/resume paths only need "persisted or not"."""
        if self._runs_root is None and self._fallback_root is None:
            validate_run_id(run_id)
            normalize_subagent_output_name(name)
            return False
        return self.output_path(run_id, name).is_file()

    def write_text(self, run_id: str, name: str, text: str) -> Path:
        path = self.output_path(run_id, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Same-directory temp file + os.replace: the completion notification
        # points at the URI unconditionally, so the file must either fully
        # land or not exist — never a truncated answer.
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                handle.write(text)
            os.replace(tmp, path)
        except BaseException:
            with suppress(OSError):
                os.unlink(tmp)
            raise
        return path

    def display_uri_for_path(self, run_id: str, path: str | Path) -> str | None:
        if self._runs_root is None and self._fallback_root is None:
            return None
        output_dir = self.output_dir(run_id)
        candidate = Path(path).expanduser().resolve(strict=False)
        if candidate.parent != output_dir:
            return None
        try:
            return subagent_uri(candidate.stem)
        except ValueError:
            return None

    def _root(self) -> Path:
        if self._runs_root is not None:
            return self._runs_root
        if self._fallback_root is None:
            # resolve() so the escape check above compares like with like
            # (macOS temp dirs live behind a /var -> /private/var symlink).
            self._fallback_root = Path(tempfile.mkdtemp(prefix="austere-subagents-")).resolve(strict=False)
        return self._fallback_root
