"""Hospital document library search (SOPs, policies, formulary, panel rules, patient FAQs).

Phase 1 ships the search side so the agent can already call it; Phase 2 adds the ingestion
pipeline (OCR, section-aware chunking, BM25 + vector hybrid, reranker). Until a library is
configured, the tool answers honestly that no documents are loaded.
"""
from __future__ import annotations

import asyncio
import threading
from typing import Any, Protocol

# One Qdrant client and one embedding model per process, shared by every tenant's library.
_SHARED: dict[tuple[str, str], Any] = {}
_SHARED_LOCK = threading.Lock()


def _shared(kind: str, key: str, factory: Any) -> Any:
    with _SHARED_LOCK:
        if (kind, key) not in _SHARED:
            _SHARED[(kind, key)] = factory()
        return _SHARED[(kind, key)]


class DocumentSearch(Protocol):
    async def search(self, query: str, top_k: int, audience: str) -> dict[str, Any]: ...


class NoDocuments:
    async def search(self, query: str, top_k: int, audience: str) -> dict[str, Any]:
        return {
            "ok": False,
            "error": "The hospital document library is not set up yet, so no SOP/policy text is available.",
            "hits": [],
        }


class QdrantDocuments:
    """Dense search over one hospital's Qdrant collection (each tenant has its own collection, so
    documents never mix between hospitals). Points carry payload:
    doc, section, page, text, audience ("staff" | "patient" | "all"), version, effective_date."""

    def __init__(self, url: str, collection: str, embedding_model: str) -> None:
        self._url = url
        self._collection = collection
        self._model_name = embedding_model
        self._client = None
        self._embedder = None

    def _ensure(self) -> None:
        if self._client is None:
            from qdrant_client import QdrantClient

            self._client = _shared("qdrant", self._url, lambda: QdrantClient(url=self._url, timeout=30))
        if self._embedder is None:
            from fastembed import TextEmbedding

            self._embedder = _shared("embed", self._model_name, lambda: TextEmbedding(model_name=self._model_name))

    def _search_sync(self, query: str, top_k: int, audience: str) -> dict[str, Any]:
        from qdrant_client.http import models as qm

        self._ensure()
        assert self._client is not None and self._embedder is not None
        if not self._client.collection_exists(self._collection):
            return NoDocumentsResult
        vector = next(iter(self._embedder.embed([query]))).tolist()
        allowed = ["all", audience] if audience == "patient" else ["all", "staff", "patient"]
        flt = qm.Filter(must=[qm.FieldCondition(key="audience", match=qm.MatchAny(any=allowed))])
        res = self._client.query_points(
            collection_name=self._collection, query=vector, limit=top_k, with_payload=True, query_filter=flt
        )
        hits = []
        for p in res.points:
            pl = p.payload or {}
            hits.append({
                "score": round(float(p.score), 4),
                "doc": pl.get("doc"),
                "section": pl.get("section"),
                "page": pl.get("page"),
                "version": pl.get("version"),
                "text": str(pl.get("text") or "")[:1500],
            })
        return {"ok": True, "hits": hits}

    async def search(self, query: str, top_k: int, audience: str) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(self._search_sync, query, top_k, audience)
        except Exception as exc:  # noqa: BLE001 - surface as tool error, never crash the turn
            return {"ok": False, "error": f"document search failed: {exc.__class__.__name__}", "hits": []}


NoDocumentsResult: dict[str, Any] = {
    "ok": False,
    "error": "The hospital document library is empty, so no SOP/policy text is available.",
    "hits": [],
}
