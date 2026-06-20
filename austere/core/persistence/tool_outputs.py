from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from austere.core.persistence.store import validate_run_id

_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9_.-]+")


@dataclass(frozen=True)
class StoredToolOutput:
    path: Path
    uri: str
    chars: int
    sha256: str


@dataclass(frozen=True)
class ToolOutputStore:
    runs_root: Path | str

    def __post_init__(self) -> None:
        object.__setattr__(self, "runs_root", Path(self.runs_root).expanduser().resolve(strict=False))

    def output_dir(self, run_id: str) -> Path:
        validate_run_id(run_id)
        root = Path(self.runs_root)
        run_dir = (root / run_id).resolve(strict=False)
        try:
            run_dir.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"invalid run id: {run_id!r}") from exc
        return run_dir / "tool_outputs"

    def write_text(
        self,
        *,
        run_id: str,
        invocation_id: str,
        text: str,
        label: str = "tool-output",
    ) -> StoredToolOutput:
        output_dir = self.output_dir(run_id)
        output_dir.mkdir(parents=True, exist_ok=True)
        encoded = text.encode("utf-8")
        digest = hashlib.sha256(encoded).hexdigest()
        path = output_dir / f"{_safe_filename(label=label, unique=invocation_id)}.txt"
        path.write_text(text, encoding="utf-8")
        return StoredToolOutput(path=path, uri=tool_output_uri(path.name), chars=len(text), sha256=digest)

    def resolve_output_path(self, run_id: str, filename: str) -> Path:
        _validate_tool_output_filename(filename)
        output_dir = self.output_dir(run_id).resolve(strict=False)
        path = (output_dir / filename).resolve(strict=False)
        try:
            path.relative_to(output_dir)
        except ValueError as exc:
            raise ValueError(f"invalid tool output filename: {filename!r}") from exc
        return path

    def delete_output_path(self, run_id: str, path: str | Path) -> bool:
        output_dir = self.output_dir(run_id).resolve(strict=False)
        candidate = Path(path).expanduser().resolve(strict=False)
        try:
            relative = candidate.relative_to(output_dir)
        except ValueError as exc:
            raise ValueError(f"invalid tool output path: {path!r}") from exc
        if len(relative.parts) != 1:
            raise ValueError(f"invalid tool output path: {path!r}")
        _validate_tool_output_filename(relative.parts[0])
        if not candidate.exists():
            return False
        if not candidate.is_file():
            raise ValueError(f"tool output path is not a file: {path!r}")
        candidate.unlink()
        return True

    def display_uri_for_path(self, run_id: str, path: str | Path) -> str | None:
        output_dir = self.output_dir(run_id).resolve(strict=False)
        candidate = Path(path).expanduser().resolve(strict=False)
        try:
            relative = candidate.relative_to(output_dir)
        except ValueError:
            return None
        if len(relative.parts) != 1:
            return None
        filename = relative.parts[0]
        try:
            _validate_tool_output_filename(filename)
        except ValueError:
            return None
        return tool_output_uri(filename)


def _safe_filename(*, label: str, unique: str) -> str:
    digest = hashlib.sha256(unique.encode("utf-8")).hexdigest()[:12]
    stem = _SAFE_FILENAME_RE.sub("-", label).strip("._-").lower()
    if not stem:
        stem = "tool-output"
    if len(stem) > 48:
        stem = stem[:48].rstrip("._-") or "tool-output"
    return f"{stem}-{digest}"


def tool_output_uri(filename: str) -> str:
    _validate_tool_output_filename(filename)
    return f"austere://tool-output/{filename}"


def _validate_tool_output_filename(filename: str) -> None:
    if not filename:
        raise ValueError("tool output filename must be non-empty")
    if "\x00" in filename:
        raise ValueError("tool output filename must not contain null bytes")
    if "/" in filename or "\\" in filename:
        raise ValueError("tool output filename must be a basename")
    if filename in {".", ".."}:
        raise ValueError("tool output filename must not be '.' or '..'")
