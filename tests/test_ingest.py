from pathlib import Path

from syncora_ai.ingest.chunking import chunk_document, split_sections
from syncora_ai.ingest.loaders import Page
from syncora_ai.ingest.manifest import Manifest
from syncora_ai.ingest.pipeline import ingest_folder

POLICY = """VISITOR POLICY
1. Purpose
This policy controls visits to admitted patients.
2. Visiting hours
2.1 General wards
Visitors are allowed from 4 PM to 7 PM. Only two visitors per patient.
2.2 ICU
One visitor at a time, for 10 minutes, after the nurse in charge allows it.
"""


def test_sections_keep_their_titles():
    titles = [t for t, _, _ in split_sections([Page(1, POLICY)])]
    assert "2.1 General wards" in titles and "2.2 ICU" in titles


def test_long_section_is_windowed_with_overlap_and_page():
    text = "3. Billing\n" + " ".join(f"Sentence number {i} about panel billing rules." for i in range(120))
    chunks = chunk_document([Page(1, "intro line"), Page(4, text)], size=400, overlap=80)
    billing = [c for c in chunks if c.section == "3. Billing"]
    assert len(billing) > 3 and all(len(c.text) <= 400 for c in billing) and billing[0].page == 4


class FakeStore:
    def __init__(self):
        self.points, self.deleted = {}, []

    def ensure_collection(self, dim):
        self.dim = dim

    def delete_doc(self, doc_id):
        self.deleted.append(doc_id)
        self.points = {k: v for k, v in self.points.items() if v["payload"]["doc_id"] != doc_id}

    def upsert(self, points):
        for p in points:
            self.points[p["id"]] = p


class FakeEmbedder:
    dim = 3

    def embed(self, texts):
        return [[float(len(t)), 0.0, 1.0] for t in texts]


def test_incremental_ingest(tmp_path: Path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "visitor_policy.md").write_text(POLICY)
    (docs / "fees.txt").write_text("CONSULTATION FEES\nGeneral OPD fee is 1500 rupees.")
    (docs / "fees.txt.meta.json").write_text('{"audience": "all", "title": "Fee schedule"}')
    store, manifest = FakeStore(), Manifest(tmp_path / "state" / "default.json")

    r1 = ingest_folder("default", docs, store, FakeEmbedder(), manifest)
    assert sorted(r1.added) == ["fees.txt", "visitor_policy.md"] and r1.chunks >= 4
    fee = next(p for p in store.points.values() if p["payload"]["doc_id"] == "fees.txt")
    assert fee["payload"]["audience"] == "all" and fee["payload"]["doc"] == "Fee schedule"

    r2 = ingest_folder("default", docs, store, FakeEmbedder(), Manifest(tmp_path / "state" / "default.json"))
    assert r2.added == [] and len(r2.unchanged) == 2

    (docs / "fees.txt").unlink()
    r3 = ingest_folder("default", docs, store, FakeEmbedder(), Manifest(tmp_path / "state" / "default.json"))
    assert r3.removed == ["fees.txt"]
    assert all(p["payload"]["doc_id"] != "fees.txt" for p in store.points.values())
