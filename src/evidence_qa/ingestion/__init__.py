"""Format-specific extraction into citable evidence records."""

from __future__ import annotations

import dataclasses
import zipfile
from io import BytesIO
from pathlib import Path

from evidence_qa.ingestion.docx import extract_docx
from evidence_qa.ingestion.pdf import extract_pdf
from evidence_qa.ingestion.xlsx import extract_xlsx
from evidence_qa.models import EvidenceChunk, IngestionReport

SUPPORTED = {".pdf": extract_pdf, ".docx": extract_docx, ".xlsx": extract_xlsx}
MAX_BYTES = 50 * 1024 * 1024
MAX_ZIP_EXPANDED = 500 * 1024 * 1024  # max sum of uncompressed entry sizes (zip-bomb guard)
CONTEXT_CHARS = 350


def _check_zip_expansion(data: bytes) -> None:
    """Reject DOCX/XLSX archives whose contents expand beyond MAX_ZIP_EXPANDED."""
    try:
        total = sum(info.file_size for info in zipfile.ZipFile(BytesIO(data)).infolist())
    except zipfile.BadZipFile:
        return  # let the format-specific parser give the user-facing error
    if total > MAX_ZIP_EXPANDED:
        raise ValueError(
            f"Archive expands to {total // (1024 * 1024)} MB; "
            f"the limit is {MAX_ZIP_EXPANDED // (1024 * 1024)} MB."
        )


def _with_neighbour_context(chunks: list[EvidenceChunk]) -> list[EvidenceChunk]:
    """Attach the previous/next record's text as read-only context.

    Answers often straddle two blocks (a list that continues on the next line,
    a sentence split by a page break). The model sees the neighbours, but the
    citation still has to be a quote from the leaf itself, so locations stay
    exact. Spreadsheet rows are independent records and get no neighbours.
    """
    out = []
    for i, chunk in enumerate(chunks):
        if chunk.file_type == "xlsx":
            out.append(chunk)
            continue
        before = chunks[i - 1].text[-CONTEXT_CHARS:] if i > 0 else ""
        after = chunks[i + 1].text[:CONTEXT_CHARS] if i + 1 < len(chunks) else ""
        out.append(dataclasses.replace(chunk, context_before=before, context_after=after))
    return out


def extract_document(filename: str, data: bytes) -> tuple[list[EvidenceChunk], IngestionReport]:
    if not data:
        raise ValueError("The document is empty.")
    if len(data) > MAX_BYTES:
        raise ValueError(f"The document is larger than {MAX_BYTES // (1024 * 1024)} MB.")
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED:
        raise ValueError(f"Unsupported format '{suffix}'. Upload a PDF, DOCX or XLSX file.")
    if suffix in (".docx", ".xlsx") and not data.startswith(b"PK"):
        raise ValueError(f"This does not look like a valid {suffix} file.")
    if suffix == ".pdf" and b"%PDF" not in data[:1024]:
        raise ValueError("This does not look like a valid PDF file.")
    if suffix in (".docx", ".xlsx"):
        _check_zip_expansion(data)

    chunks, report = SUPPORTED[suffix](filename, data)
    if not chunks:
        detail = " ".join(report.warnings) or "The file may be scanned or empty."
        raise ValueError(f"No readable text was extracted. {detail}")
    return _with_neighbour_context(chunks), report
