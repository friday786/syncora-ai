"""CLI: python -m syncora_ai.ingest --tenant <id> --dir <folder> [--audience staff|patient|all]"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from ..config import load_settings
from ..tenants import TenantError, TenantRegistry
from .manifest import Manifest
from .pipeline import AUDIENCES, FastEmbedder, QdrantStore, ingest_folder


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m syncora_ai.ingest", description=__doc__)
    ap.add_argument("--tenant", required=True, help="hospital id from the tenant registry (e.g. default)")
    ap.add_argument("--dir", required=True, type=Path, help="folder with .pdf/.docx/.md/.txt documents")
    ap.add_argument("--audience", default="staff", choices=AUDIENCES, help="who may see these documents")
    ap.add_argument("--version", default=None, help="document set version, e.g. 2026-12")
    ap.add_argument("--state-dir", type=Path, default=Path(os.environ.get("INGEST_STATE_DIR", ".ingest-state")))
    ap.add_argument("--dry-run", action="store_true", help="only list and chunk; write nothing")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    settings = load_settings()
    try:
        tenant = TenantRegistry.load(default_collection=settings.documents_collection).resolve(args.tenant)
    except TenantError as exc:
        print(f"tenant error: {exc}", file=sys.stderr)
        return 2
    if not args.dir.is_dir():
        print(f"not a folder: {args.dir}", file=sys.stderr)
        return 2
    if not args.dry_run and not settings.qdrant_url:
        print("QDRANT_URL is not set (use --dry-run to test chunking without it)", file=sys.stderr)
        return 2

    store = None if args.dry_run else QdrantStore(settings.qdrant_url, tenant.documents_collection)
    embedder = None if args.dry_run else FastEmbedder(settings.embedding_model)
    manifest = Manifest(args.state_dir / f"{tenant.id}.json")
    r = ingest_folder(tenant.id, args.dir, store, embedder, manifest, args.audience, args.version, args.dry_run)

    print(f"tenant={tenant.id} collection={tenant.documents_collection}")
    print(f"added/updated: {len(r.added)}  unchanged: {len(r.unchanged)}  removed: {len(r.removed)}  chunks: {r.chunks}")
    for w in r.warnings:
        print(f"WARNING {w}")
    for e in r.errors:
        print(f"ERROR {e}")
    return 1 if r.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
