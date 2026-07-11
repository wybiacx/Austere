from __future__ import annotations

import os
import re
import tempfile
from contextlib import suppress
from pathlib import Path

from austere.core.persistence.store import validate_run_id

PLAN_URI_PREFIX = "austere://plans/"
_PLAN_NAME_RE = re.compile(r"[A-Za-z0-9._-]+")
_MAX_PLAN_NAME_LENGTH = 64


def plan_uri(name: str) -> str:
    return f"{PLAN_URI_PREFIX}{normalize_plan_file_name(name)}"


def normalize_plan_file_name(name: str) -> str:
    """Validate an (untrusted, possibly agent-chosen) plan file name.

    Appends the ``.md`` extension when missing, then enforces: basename only,
    no null bytes, not ``.``/``..``, charset ``[A-Za-z0-9._-]``, a non-empty
    stem, and a total length cap. Raises ``ValueError`` otherwise.
    """

    name = (name or "").strip()
    if not name:
        raise ValueError("plan file name must be non-empty")
    if "\x00" in name:
        raise ValueError("plan file name must not contain null bytes")
    if "/" in name or "\\" in name:
        raise ValueError("plan file name must be a basename")
    if not name.endswith(".md"):
        name = f"{name}.md"
    stem = name[: -len(".md")]
    if not stem or stem in {".", ".."} or stem.endswith("."):
        raise ValueError(f"invalid plan file name: {name!r}")
    if len(name) > _MAX_PLAN_NAME_LENGTH:
        raise ValueError(f"plan file name exceeds {_MAX_PLAN_NAME_LENGTH} characters: {name!r}")
    if _PLAN_NAME_RE.fullmatch(name) is None:
        raise ValueError(
            f"invalid plan file name: {name!r} (use letters, digits, '.', '_', '-')"
        )
    return name


class PlanFileStore:
    """Per-run plan draft storage backing the ``austere://plans/`` namespace.

    Plan drafts are stored as named files under ``<runs_root>/<run_id>/plan/``
    (e.g. ``plan-fix-auth.md``); a run may hold several. The store is plain
    name-addressed storage: callers pick the name, and :meth:`write_text`
    replaces that file's content — which planning session may target which
    file is the plan-mode provider's concern (its per-activation pointer),
    not this layer's. With a ``None`` root (in-memory run stores keep run
    data off disk) the store lazily materializes an ephemeral temp directory
    on first use — plan drafts are working files for the live session, not
    persisted run data.

    Writes go through :meth:`write_text` only; the resource handler exposes
    the files read-only, so the plan-mode tools stay the single write path.
    """

    def __init__(self, runs_root: Path | str | None) -> None:
        self._runs_root = (
            Path(runs_root).expanduser().resolve(strict=False) if runs_root is not None else None
        )
        self._fallback_root: Path | None = None

    def plan_dir(self, run_id: str) -> Path:
        validate_run_id(run_id)
        root = self._root()
        run_dir = (root / run_id).resolve(strict=False)
        try:
            run_dir.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"invalid run id: {run_id!r}") from exc
        return run_dir / "plan"

    def plan_path(self, run_id: str, name: str) -> Path:
        return self.plan_dir(run_id) / normalize_plan_file_name(name)

    def list_names(self, run_id: str) -> list[str]:
        if self._runs_root is None and self._fallback_root is None:
            validate_run_id(run_id)
            return []
        plan_dir = self.plan_dir(run_id)
        if not plan_dir.is_dir():
            return []
        return sorted(path.name for path in plan_dir.iterdir() if path.is_file() and path.suffix == ".md")

    def read_text(self, run_id: str, name: str) -> str | None:
        if self._runs_root is None and self._fallback_root is None:
            # Nothing was ever written; don't materialize the temp root for a read.
            validate_run_id(run_id)
            normalize_plan_file_name(name)
            return None
        path = self.plan_path(run_id, name)
        if not path.is_file():
            return None
        return path.read_text(encoding="utf-8")

    def write_text(self, run_id: str, name: str, text: str) -> Path:
        path = self.plan_path(run_id, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Same-directory temp file + os.replace so a crash mid-write can never
        # leave a truncated plan behind — the reviewed document either fully
        # lands or the previous content survives.
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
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
        plan_dir = self.plan_dir(run_id)
        candidate = Path(path).expanduser().resolve(strict=False)
        if candidate.parent != plan_dir:
            return None
        try:
            return plan_uri(candidate.name)
        except ValueError:
            return None

    def _root(self) -> Path:
        if self._runs_root is not None:
            return self._runs_root
        if self._fallback_root is None:
            # resolve() so the escape check below compares like with like
            # (macOS temp dirs live behind a /var -> /private/var symlink).
            self._fallback_root = Path(tempfile.mkdtemp(prefix="austere-plans-")).resolve(strict=False)
        return self._fallback_root
