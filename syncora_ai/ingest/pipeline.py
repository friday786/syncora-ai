"""Walk a folder, chunk changed files, embed them and write them to the hospital's collection."""
from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .chunking import chunk_document
from .loaders import SUPPORTED, load
from .manifest import Manifest, file_hash

log = logging.getLogger("syncora_ai.ingest")
AUDIENCES = ("staff", "patient", "all")


class VectorStore(Protocol):
    def ensure_collection(self, dim: int) -> None: ...
    def delete_doc(self, doc_id: str) -> None: ...
    def upsert(self, points: list[dict[str, Any]]) -> None: ...


class Embedder(Protocol):
    dim: int

    def embed(self, texts: list[str]) -> list[list[float]]: ...


@dataclass
class IngestReport:
    added: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    chunks: int = 0
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _metadata(path: Path, default_audience: str, version: str | None) -> dict[str, Any]:
    """Optional sidecar `<file>.meta.json`: {"title", "audience", "version", "effective_date", "department"}."""
    meta: dict[str, Any] = {"title": path.stem.replace("_", " "), "audience": default_audience, "version": version}
    side = path.with_name(path.name + ".meta.json")
    if side.exists():
        meta.update(json.loads(side.read_text(encoding="utf-8")))
    if meta["audience"] not in AUDIENCES:
        raise ValueError(f"{path.name}: audience must be one of {AUDIENCES}")
    return meta


def ingest_folder(
    tenant_id: str,
    folder: Path,
    store: VectorStore | None,
    embedder: Embedder | None,
    manifest: Manifest,
    default_audience: str = "staff",
    version: str | None = None,
    dry_run: bool = False,
) -> IngestReport:
    report = IngestReport()
    files = sorted(p for p in folder.rglob("*") if p.is_file() and p.suffix.lower() in SUPPORTED)
    present: set[str] = set()
    if not dry_run and store is not None and embedder is not None:
        store.ensure_collection(embedder.dim)

    for path in files:
        doc_id = path.relative_to(folder).as_posix()
        present.add(doc_id)
        digest = file_hash(path)
        if not manifest.changed(doc_id, digest):
            report.unchanged.append(doc_id)
            continue
        try:
            meta = _metadata(path, default_audience, version)
            loaded = load(path)
            report.warnings.extend(f"{doc_id}: {w}" for w in loaded.warnings)
            chunks = chunk_document(loaded.pages)
            if not chunks:
                report.warnings.append(f"{doc_id}: no text found, skipped")
                continue
            if not dry_run:
                assert store is not None and embedder is not None
                vectors = embedder.embed([f"{c.section}\n{c.text}" if c.section else c.text for c in chunks])
                points = [
                    {
                        "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{tenant_id}/{doc_id}/{c.index}")),
                        "vector": vec,
                        "payload": {
                            "tenant": tenant_id, "doc_id": doc_id, "doc": meta["title"], "section": c.section,
                            "page": c.page, "text": c.text, "audience": meta["audience"],
                            "version": meta.get("version"), "effective_date": meta.get("effective_date"),
                            "department": meta.get("department"), "sha256": digest,
                        },
                    }
                    for c, vec in zip(chunks, vectors)
                ]
                store.delete_doc(doc_id)  # drop the old version's chunks first
                store.upsert(points)
                manifest.set(doc_id, digest)
            report.added.append(doc_id)
            report.chunks += len(chunks)
        except Exception as exc:  # noqa: BLE001 - one bad file must not stop the run
            log.exception("failed to ingest %s", doc_id)
            report.errors.append(f"{doc_id}: {exc}")

    for doc_id in manifest.missing(present):
        if not dry_run and store is not None:
            store.delete_doc(doc_id)
            manifest.remove(doc_id)
        report.removed.append(doc_id)

    if not dry_run:
        manifest.save()
    return report


class QdrantStore:
    def __init__(self, url: str, collection: str) -> None:
        from qdrant_client import QdrantClient

        self._client = QdrantClient(url=url, timeout=60)
        self._collection = collection

    def ensure_collection(self, dim: int) -> None:
        from qdrant_client.http import models as qm

        if not self._client.collection_exists(self._collection):
            self._client.create_collection(
                self._collection, vectors_config=qm.VectorParams(size=dim, distance=qm.Distance.COSINE)
            )
            for key in ("audience", "doc_id"):
                self._client.create_payload_index(self._collection, key, qm.PayloadSchemaType.KEYWORD)

    def delete_doc(self, doc_id: str) -> None:
        from qdrant_client.http import models as qm

        if not self._client.collection_exists(self._collection):
            return
        self._client.delete(
            self._collection,
            points_selector=qm.FilterSelector(
                filter=qm.Filter(must=[qm.FieldCondition(key="doc_id", match=qm.MatchValue(value=doc_id))])
            ),
        )

    def upsert(self, points: list[dict[str, Any]]) -> None:
        from qdrant_client.http import models as qm

        for i in range(0, len(points), 128):
            batch = points[i : i + 128]
            self._client.upsert(
                self._collection,
                points=[qm.PointStruct(id=p["id"], vector=p["vector"], payload=p["payload"]) for p in batch],
            )


class FastEmbedder:
    def __init__(self, model_name: str) -> None:
        from fastembed import TextEmbedding

        self._model = TextEmbedding(model_name=model_name)
        self.dim = len(next(iter(self._model.embed(["dimension probe"]))))

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [v.tolist() for v in self._model.embed(texts)]
