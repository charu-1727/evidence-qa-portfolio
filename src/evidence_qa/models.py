"""Core data types shared by ingestion, retrieval, generation and batch."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal

Status = Literal["answered", "not_found"]


@dataclass(frozen=True)
class SourceLocation:
    """Where a piece of evidence lives, in terms a human auditor can follow."""

    label: str  # human readable, e.g. "Page 4" or "Sheet 'SoA', A8:J8"
    page: int | None = None  # 1-based physical PDF page
    page_label: str | None = None  # printed page label when the PDF defines one
    section: str | None = None  # DOCX heading path "Policy > 4 Access control"
    paragraph: int | None = None  # 1-based paragraph index within the section
    doc_paragraph: int | None = None  # 1-based paragraph index in the whole DOCX
    table: int | None = None
    row: int | None = None
    sheet: str | None = None
    cell_range: str | None = None
    bbox: tuple[float, float, float, float] | None = None  # PDF points

    def to_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v is not None}


@dataclass(frozen=True)
class EvidenceChunk:
    """One retrievable, citable unit of evidence (a leaf: block, paragraph, row)."""

    id: str
    document_name: str
    file_type: str
    text: str
    location: SourceLocation
    heading: str | None = None
    # Text shown to the model around this leaf (e.g. neighbouring paragraphs),
    # never used as a citation target on its own.
    context_before: str = ""
    context_after: str = ""
    identifiers: tuple[str, ...] = ()  # normalised control/section IDs found in the text
    metadata: dict = field(default_factory=dict)


@dataclass
class IngestionReport:
    """What we could and could not read. Shown to the user, never hidden."""

    document_name: str
    file_type: str
    records: int = 0
    pages: int | None = None
    pages_without_text: list[int] = field(default_factory=list)
    tables: int = 0
    sheets: list[str] = field(default_factory=list)
    hidden_sheets: list[str] = field(default_factory=list)
    formula_cells_without_value: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Citation:
    chunk: EvidenceChunk
    quote: str
    verified: bool  # quote was found in the cited chunk
    match_score: float  # 1.0 exact, fuzzy otherwise
    span: tuple[int, int] | None = None  # char offsets of the quote in chunk.text

    def to_dict(self) -> dict:
        return {
            "evidence_id": self.chunk.id,
            "document": self.chunk.document_name,
            "location": self.chunk.location.label,
            "location_detail": self.chunk.location.to_dict(),
            "quote": self.quote,
            "verified": self.verified,
            "match_score": round(self.match_score, 3),
            "span": list(self.span) if self.span else None,
            "evidence_text": self.chunk.text,
        }
