"""Turn files into pages of text. PDF and Word support are optional extras."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

SUPPORTED = {".txt", ".md", ".pdf", ".docx"}


@dataclass
class Page:
    number: int  # 1-based
    text: str


@dataclass
class LoadedDocument:
    path: Path
    pages: list[Page]
    warnings: list[str]


def load(path: Path) -> LoadedDocument:
    ext = path.suffix.lower()
    if ext in (".txt", ".md"):
        return LoadedDocument(path, [Page(1, path.read_text(encoding="utf-8", errors="replace"))], [])
    if ext == ".pdf":
        return _load_pdf(path)
    if ext == ".docx":
        return _load_docx(path)
    raise ValueError(f"unsupported file type {ext}")


def _load_pdf(path: Path) -> LoadedDocument:
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover - depends on optional extra
        raise RuntimeError("PDF support needs: pip install -r requirements-ingest.txt") from exc
    reader = PdfReader(str(path))
    pages, empty = [], []
    for i, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        if text:
            pages.append(Page(i, text))
        else:
            empty.append(i)
    warnings = []
    if empty:
        # Scanned pages have no text layer. OCR (e.g. Tesseract/ocrmypdf) must run first.
        warnings.append(f"{len(empty)} page(s) have no text layer (scanned?): {empty[:10]} — run OCR first")
    return LoadedDocument(path, pages, warnings)


def _load_docx(path: Path) -> LoadedDocument:
    try:
        import docx  # python-docx
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("Word support needs: pip install -r requirements-ingest.txt") from exc
    document = docx.Document(str(path))
    lines = []
    for para in document.paragraphs:
        text = para.text.strip()
        if not text:
            continue
        style = (para.style.name or "").lower() if para.style is not None else ""
        lines.append(f"# {text}" if style.startswith("heading") else text)
    return LoadedDocument(path, [Page(1, "\n".join(lines))], [])
