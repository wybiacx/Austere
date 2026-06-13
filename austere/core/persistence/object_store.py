from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any


class ContentObjectStore:
    def __init__(self, root: Path, *, create: bool = True) -> None:
        self.root = root
        self.tmp = root.parent / "tmp"
        if create:
            self.root.mkdir(parents=True, exist_ok=True)
            self.tmp.mkdir(parents=True, exist_ok=True)

    def put_json(self, value: Any) -> str:
        return self.put_bytes(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8"))

    def read_json(self, object_hash: str) -> Any:
        return json.loads(self.read_bytes(object_hash).decode("utf-8"))

    def put_bytes(self, data: bytes) -> str:
        object_hash = hashlib.sha256(data).hexdigest()
        target = self.path_for(object_hash)
        if target.exists():
            return object_hash
        target.parent.mkdir(parents=True, exist_ok=True)
        self.tmp.mkdir(parents=True, exist_ok=True)
        tmp = self.tmp / f"{object_hash}.tmp"
        tmp.write_bytes(data)
        os.replace(tmp, target)
        return object_hash

    def read_bytes(self, object_hash: str) -> bytes:
        return self.path_for(object_hash).read_bytes()

    def path_for(self, object_hash: str) -> Path:
        if len(object_hash) < 2 or any(char not in "0123456789abcdef" for char in object_hash):
            raise ValueError(f"invalid object hash: {object_hash!r}")
        return self.root / "sha256" / object_hash[:2] / object_hash

    def gc(self, referenced_hashes: set[str]) -> None:
        sha_root = self.root / "sha256"
        if not sha_root.exists():
            return
        for path in sha_root.glob("*/*"):
            if path.is_file() and path.name not in referenced_hashes:
                path.unlink()
        for path in sorted(sha_root.glob("*"), reverse=True):
            if path.is_dir():
                try:
                    path.rmdir()
                except OSError:
                    pass
