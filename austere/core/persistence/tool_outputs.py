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

    def write_text(self, *, run_id: str, invocation_id: str, text: str) -> StoredToolOutput:
        output_dir = self.output_dir(run_id)
        output_dir.mkdir(parents=True, exist_ok=True)
        encoded = text.encode("utf-8")
        digest = hashlib.sha256(encoded).hexdigest()
        path = output_dir / f"{_safe_filename(invocation_id)}.txt"
        path.write_text(text, encoding="utf-8")
        return StoredToolOutput(path=path, chars=len(text), sha256=digest)


def _safe_filename(invocation_id: str) -> str:
    digest = hashlib.sha256(invocation_id.encode("utf-8")).hexdigest()[:12]
    stem = _SAFE_FILENAME_RE.sub("_", invocation_id).strip("._")
    if not stem:
        stem = "tool-output"
    if len(stem) > 140:
        stem = stem[:120]
    return f"{stem}-{digest}"
