"""Immutable per-run web materials; URL indexes are published after the files."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
from contextlib import suppress
from dataclasses import asdict, dataclass
from pathlib import Path

from austere.core.persistence.store import validate_run_id

WEB_URI_PREFIX = "austere://web/"
_NAME = re.compile(r"[0-9a-f]{64}\.(?:md|raw|json)")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class WebPage:
    page_id: str
    original_url: str
    final_url: str
    fetched_at: str
    content_type: str
    text: str
    notice: str = ""
    source_truncated: bool = False

    @property
    def uri(self) -> str:
        return f"{WEB_URI_PREFIX}{self.page_id}.md"


class WebPageStore:
    def __init__(self, runs_root: Path | str | None):
        self._root = Path(runs_root).expanduser().resolve() if runs_root is not None else None
        self._guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}

    def fetch_lock(self, run_id: str) -> threading.Lock:
        # Serialize material acquisition within a run, including redirect aliases.
        # Readers run independently once the material has been acquired.
        with self._guard:
            return self._locks.setdefault(run_id, threading.Lock())

    def output_dir(self, run_id: str) -> Path:
        validate_run_id(run_id)
        with self._guard:
            if self._root is None:
                self._root = Path(tempfile.mkdtemp(prefix="austere-web-")).resolve()
        path = (self._root / run_id / "web").resolve()
        path.relative_to(self._root)
        return path

    def resolve_path(self, run_id: str, name: str) -> Path:
        if not _NAME.fullmatch(name):
            raise ValueError("invalid web resource name")
        root = self.output_dir(run_id)
        path = (root / name).resolve()
        path.relative_to(root)
        return path

    def lookup(self, run_id: str, url: str) -> WebPage | None:
        try:
            index = self._index_path(run_id, url)
            page_id = json.loads(index.read_text())["page_id"]
            metadata = json.loads(self.resolve_path(run_id, f"{page_id}.json").read_text())
            if not isinstance(metadata, dict):
                return None
            if metadata.pop("version") != 1:
                return None
            for key in ("page_id", "original_url", "final_url", "fetched_at", "content_type", "notice"):
                if not isinstance(metadata.get(key), str):
                    return None
            if not isinstance(metadata.get("source_truncated"), bool):
                return None
            text_bytes = self.resolve_path(run_id, f"{page_id}.md").read_bytes()
            raw = self.resolve_path(run_id, f"{page_id}.raw").read_bytes()
            if digest(text_bytes) != metadata.pop("text_sha256") or digest(raw) != metadata.pop("raw_sha256"):
                return None
            if metadata["page_id"] != page_id:
                return None
            return WebPage(text=text_bytes.decode("utf-8"), **metadata)
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def save(self, run_id: str, page: WebPage, raw: bytes, urls: list[str]) -> None:
        metadata = asdict(page)
        text_bytes = metadata.pop("text").encode("utf-8")
        metadata.update(version=1, text_sha256=digest(text_bytes), raw_sha256=digest(raw))
        self._write(self.resolve_path(run_id, f"{page.page_id}.raw"), raw)
        self._write(self.resolve_path(run_id, f"{page.page_id}.md"), text_bytes)
        self._write(self.resolve_path(run_id, f"{page.page_id}.json"), json.dumps(metadata).encode())
        self.add_aliases(run_id, page, urls)

    def add_aliases(self, run_id: str, page: WebPage, urls: list[str]) -> None:
        for url in set(urls):
            path = self._index_path(run_id, url)
            self._write(path, json.dumps({"page_id": page.page_id}).encode())

    def _index_path(self, run_id: str, url: str) -> Path:
        root = self.output_dir(run_id)
        path = (root / "index" / f"{digest(url.encode())}.json").resolve()
        path.relative_to(root)
        return path

    @staticmethod
    def _write(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".web-")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.replace(temporary, path)
        except BaseException:
            with suppress(OSError):
                os.unlink(temporary)
            raise
