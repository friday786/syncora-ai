"""Section-aware chunking.

Policies and SOPs are written in numbered sections ("3.2 Visiting hours"). Cutting text at a fixed
size splits rules in half and loses which section they belong to (a weakness of the original
Greenfield ingestion). Here we first split into sections at headings, then cut long sections into
overlapping windows at paragraph/sentence boundaries, and every chunk keeps its section title and
page so answers can cite "Visitor Policy, §3.2, p. 4".
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .loaders import Page

_HEADING = re.compile(
    r"^\s*(?:"
    r"#{1,6}\s+.+"                                   # markdown heading
    r"|(?:section|chapter|part)\s+[\dIVXivx]+[.:)]?\s*.*"  # Section 4 / Chapter II
    r"|\d{1,2}(?:\.\d{1,2}){0,3}[.)]?\s+[A-Z].{2,80}"  # 3.2 Visiting hours
    r"|[A-Z][A-Z0-9 &/,()-]{3,80}"                   # ALL CAPS TITLE
    r")\s*$"
)


@dataclass
class Chunk:
    text: str
    section: str
    page: int
    index: int = 0


def _is_heading(line: str) -> bool:
    stripped = line.strip()
    if not stripped or len(stripped) > 90 or stripped.endswith((".", ",", ";")) and not stripped[:1].isdigit():
        return False
    return bool(_HEADING.match(stripped))


def _clean_heading(line: str) -> str:
    return line.strip().lstrip("#").strip()


def split_sections(pages: list[Page]) -> list[tuple[str, int, str]]:
    """Return (section title, first page, body) in document order."""
    sections: list[tuple[str, int, list[str]]] = []
    title, start_page, buf = "", pages[0].number if pages else 1, []
    for page in pages:
        for line in page.text.splitlines():
            if _is_heading(line):
                if any(b.strip() for b in buf):
                    sections.append((title, start_page, buf))
                title, start_page, buf = _clean_heading(line), page.number, []
            else:
                if not any(b.strip() for b in buf):
                    start_page = page.number
                buf.append(line)
    if any(b.strip() for b in buf):
        sections.append((title, start_page, buf))
    return [(t, p, "\n".join(b).strip()) for t, p, b in sections]


def _windows(text: str, size: int, overlap: int) -> list[str]:
    text = re.sub(r"[ \t]+", " ", text).strip()
    if len(text) <= size:
        return [text] if text else []
    out, start = [], 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            # Prefer to end at a paragraph, then a sentence, then a space.
            for sep in ("\n\n", ". ", "۔ ", "\n", " "):
                cut = text.rfind(sep, start + size // 2, end)
                if cut != -1:
                    end = cut + len(sep)
                    break
        piece = text[start:end].strip()
        if piece:
            out.append(piece)
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return out


def chunk_document(pages: list[Page], size: int = 900, overlap: int = 150) -> list[Chunk]:
    chunks: list[Chunk] = []
    for title, page, body in split_sections(pages):
        for piece in _windows(body, size, overlap):
            chunks.append(Chunk(text=piece, section=title, page=page, index=len(chunks)))
    return chunks
