from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from core_v2.persistence.codec import snapshot_from_dict, snapshot_to_dict
from core_v2.persistence.snapshot import RunSnapshot


class RunStore(Protocol):
    def save(self, snapshot: RunSnapshot) -> None: ...

    def load(self, run_id: str) -> RunSnapshot: ...

    def list(self) -> list[RunSnapshot]: ...

    def delete(self, run_id: str) -> None: ...


@dataclass
class FileRunStore:
    root: Path | str = Path.home() / ".austere"

    def __post_init__(self) -> None:
        self.root = Path(self.root)

    def save(self, snapshot: RunSnapshot) -> None:
        run_dir = self._run_dir(snapshot.run_id)
        run_dir.mkdir(parents=True, exist_ok=True)
        target = run_dir / "snapshot.json"
        tmp = run_dir / "snapshot.json.tmp"
        tmp.write_text(
            json.dumps(snapshot_to_dict(snapshot), ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        os.replace(tmp, target)

    def load(self, run_id: str) -> RunSnapshot:
        path = self._snapshot_path(run_id)
        data = json.loads(path.read_text(encoding="utf-8"))
        return snapshot_from_dict(data)

    def list(self) -> list[RunSnapshot]:
        if not self.root.exists():
            return []
        snapshots: list[RunSnapshot] = []
        for path in sorted(self.root.glob("*/snapshot.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            snapshots.append(snapshot_from_dict(data))
        return snapshots

    def delete(self, run_id: str) -> None:
        run_dir = self._run_dir(run_id)
        snapshot = run_dir / "snapshot.json"
        tmp = run_dir / "snapshot.json.tmp"
        if snapshot.exists():
            snapshot.unlink()
        if tmp.exists():
            tmp.unlink()
        try:
            run_dir.rmdir()
        except FileNotFoundError:
            return
        except OSError:
            return

    def _run_dir(self, run_id: str) -> Path:
        return self.root / run_id

    def _snapshot_path(self, run_id: str) -> Path:
        return self._run_dir(run_id) / "snapshot.json"
