"""PDF extraction: text blocks with page + bbox, tables as header-keyed rows.

Design notes
- The citation unit is a text block (or table row) on a physical page. We also
  keep the printed page label (e.g. "iv" or "27") when the PDF defines one,
  because SOC 2 reports number front matter differently from the PDF viewer.
- Repeated short text in the top/bottom margin (headers, footers, page numbers)
  is removed so it does not pollute retrieval.
- Tables found by PyMuPDF become one record per row with the header repeated
  ("Control: CC6.1 | Test result: No exceptions"), because a row flattened into
  a paragraph loses the column meaning.
- Pages with almost no extractable text but with images are reported as likely
  scans instead of silently producing an empty policy.
"""

from __future__ import annotations

import re
from collections import defaultdict
from hashlib import sha256

import pymupdf

if hasattr(pymupdf, "no_recommend_layout"):
    pymupdf.no_recommend_layout()

from evidence_qa.identifiers import identifier_set
from evidence_qa.models import EvidenceChunk, IngestionReport, SourceLocation

MAX_BLOCK_CHARS = 1200
SCAN_TEXT_THRESHOLD = 25


def _margin_band(bbox, page_height: float) -> str:
    if bbox[1] <= page_height * 0.08:
        return "top"
    if bbox[3] >= page_height * 0.92:
        return "bottom"
    return "body"


def _repeat_key(text: str, band: str) -> tuple[str, str]:
    normalized = re.sub(r"\d+", "#", text).strip().casefold()
    return band, normalized


def _split_long(text: str, limit: int = MAX_BLOCK_CHARS) -> list[str]:
    if len(text) <= limit:
        return [text]
    sentences = re.split(r"(?<=[.;:])\s+", text)
    parts, current = [], ""
    for sentence in sentences:
        if current and len(current) + len(sentence) + 1 > limit:
            parts.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current:
        parts.append(current)
    return parts


def _looks_like_heading(text: str) -> bool:
    return (
        len(text) <= 90
        and not text.rstrip().endswith((".", ",", ";"))
        and sum(ch.isalpha() for ch in text) >= 3
        and len(text.split()) <= 12
    )


def _overlap(a, b) -> float:
    x0, y0 = max(a[0], b[0]), max(a[1], b[1])
    x1, y1 = min(a[2], b[2]), min(a[3], b[3])
    if x1 <= x0 or y1 <= y0:
        return 0.0
    area = (a[2] - a[0]) * (a[3] - a[1]) or 1.0
    return (x1 - x0) * (y1 - y0) / area


def _cell(value) -> str:
    return " ".join(str(value).split()) if value is not None else ""


def _tables_on_page(page) -> list[dict]:
    try:
        found = page.find_tables()
    except Exception:  # noqa: BLE001  # table detection is best effort
        return []
    tables = []
    for table in found.tables:
        rows = table.extract()
        if not rows or len(rows) < 2 or max(len(r) for r in rows) < 2:
            continue
        header = [_cell(v) for v in rows[0]]
        if sum(bool(h) for h in header) < 2:
            continue
        tables.append({"bbox": tuple(table.bbox), "header": header, "rows": rows[1:],
                       "row_boxes": [tuple(r.bbox) for r in table.rows[1:]]})
    return tables


def extract_pdf(filename: str, data: bytes, detect_tables: bool = True):
    document_id = sha256(data).hexdigest()[:12]
    report = IngestionReport(document_name=filename, file_type="pdf")
    candidates = []  # (page, order, kind, text, bbox, band, extra)
    margin_pages = defaultdict(set)

    with pymupdf.open(stream=data, filetype="pdf") as document:
        if document.needs_pass:
            raise ValueError("The PDF is password protected.")
        report.pages = document.page_count
        for page_number, page in enumerate(document, start=1):
            try:
                page_label = page.get_label() or None
            except Exception:  # noqa: BLE001
                page_label = None
            page_text = page.get_text("text")
            if len(page_text.strip()) < SCAN_TEXT_THRESHOLD and page.get_images():
                report.pages_without_text.append(page_number)
                continue

            tables = _tables_on_page(page) if detect_tables else []
            report.tables += len(tables)
            order = 0
            for block in page.get_text("blocks", sort=True):
                if len(block) < 7 or block[6] != 0:
                    continue
                text = " ".join(block[4].split())
                if not text:
                    continue
                bbox = tuple(float(v) for v in block[:4])
                if any(_overlap(bbox, t["bbox"]) > 0.5 for t in tables):
                    continue  # represented as table rows instead
                band = _margin_band(bbox, page.rect.height)
                key = _repeat_key(text, band)
                order += 1
                candidates.append((page_number, order, "text", text, bbox, band, key, page_label))
                if band != "body" and len(text) < 200:
                    margin_pages[key].add(page_number)

            for t_index, table in enumerate(tables, start=1):
                for r_index, row in enumerate(table["rows"], start=1):
                    values = [_cell(v) for v in row]
                    if not any(values):
                        continue
                    parts = []
                    for column, value in enumerate(values):
                        name = table["header"][column] if column < len(table["header"]) else ""
                        parts.append(f"{name}: {value or '(blank)'}" if name else value)
                    bbox = table["row_boxes"][r_index - 1] if r_index - 1 < len(table["row_boxes"]) else table["bbox"]
                    order += 1
                    candidates.append((page_number, order, "table", " | ".join(p for p in parts if p),
                                       tuple(bbox), "body", (t_index, r_index), page_label))

    min_repeats = 3 if (report.pages or 0) >= 4 else 99
    boilerplate = {key for key, pages in margin_pages.items() if len(pages) >= min_repeats}

    chunks: list[EvidenceChunk] = []
    heading_by_page: dict[int, str] = {}
    for page_number, order, kind, text, bbox, band, extra, page_label in candidates:
        if kind == "text" and band != "body" and extra in boilerplate:
            continue
        if kind == "text" and _looks_like_heading(text):
            heading_by_page[page_number] = text
        heading = heading_by_page.get(page_number)
        page_part = f"Page {page_number}"
        if page_label and page_label != str(page_number):
            page_part += f" (printed page {page_label})"
        if kind == "table":
            t_index, r_index = extra
            label = f"{page_part}, table {t_index}, row {r_index}"
            pieces = [text]
            loc_extra = {"table": t_index, "row": r_index}
        else:
            label = page_part
            pieces = _split_long(text)
            loc_extra = {}
        for piece_index, piece in enumerate(pieces, start=1):
            suffix = f"-{piece_index}" if len(pieces) > 1 else ""
            chunk_id = (f"{document_id}:pdf:p{page_number}:t{extra[0]}r{extra[1]}" if kind == "table"
                        else f"{document_id}:pdf:p{page_number}:b{order}{suffix}")
            chunks.append(EvidenceChunk(
                id=chunk_id,
                document_name=filename,
                file_type="pdf",
                text=piece,
                heading=heading if heading != piece else None,
                location=SourceLocation(label=label, page=page_number, page_label=page_label,
                                        bbox=tuple(round(v, 1) for v in bbox), **loc_extra),
                identifiers=tuple(sorted(identifier_set(piece))),
                metadata={"kind": kind},
            ))

    if report.pages_without_text:
        pages = report.pages_without_text
        shown = ", ".join(map(str, pages[:15])) + (" ..." if len(pages) > 15 else "")
        report.warnings.append(
            f"{len(pages)} page(s) look scanned (images with no text layer) and were NOT indexed: "
            f"{shown}. Answers cannot come from these pages; run OCR first."
        )
    report.records = len(chunks)
    return chunks, report
