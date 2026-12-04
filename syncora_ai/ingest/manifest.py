"""Remembers which files were ingested (by content hash) so re-runs only process changes."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path


def file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


class Manifest:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.entries: dict[str, str] = {}
        if path.exists():
            self.entries = json.loads(path.read_text(encoding="utf-8")).get("files", {})

    def changed(self, doc_id: str, digest: str) -> bool:
        return self.entries.get(doc_id) != digest

    def set(self, doc_id: str, digest: str) -> None:
        self.entries[doc_id] = digest

    def remove(self, doc_id: str) -> None:
        self.entries.pop(doc_id, None)

    def missing(self, present: set[str]) -> list[str]:
        return sorted(set(self.entries) - present)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"files": self.entries}, indent=2, sort_keys=True), encoding="utf-8")
