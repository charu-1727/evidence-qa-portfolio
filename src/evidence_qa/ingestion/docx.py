"""DOCX extraction: paragraphs under a heading path, tables as header-keyed rows.

Design notes
- Citations use the heading path plus the paragraph's position *within that
  section* ("Section '4 Access control', paragraph 3"). A raw document-wide
  paragraph index is kept for tracing but is not something an auditor can find.
- We walk the XML body ourselves so content inside content controls (w:sdt),
  which many policy templates use, is not skipped.
- Table rows repeat the header ("Owner: Security Lead"); nested tables are
  walked recursively; horizontally merged cells (repeated by python-docx) are
  de-duplicated.
- Headers/footers are skipped on purpose: they are boilerplate in policies.
"""

from __future__ import annotations

import dataclasses
from hashlib import sha256
from io import BytesIO

from docx import Document
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph

from evidence_qa.identifiers import identifier_set
from evidence_qa.models import EvidenceChunk, IngestionReport, SourceLocation


def _iter_blocks(parent_element, parent):
    """Yield Paragraph / Table objects in document order, descending into w:sdt."""
    for child in parent_element.iterchildren():
        if child.tag == qn("w:p"):
            yield Paragraph(child, parent)
        elif child.tag == qn("w:tbl"):
            yield Table(child, parent)
        elif child.tag == qn("w:sdt"):
            content = child.find(qn("w:sdtContent"))
            if content is not None:
                yield from _iter_blocks(content, parent)


def _heading_level(paragraph: Paragraph) -> int | None:
    name = (paragraph.style.name if paragraph.style is not None else "") or ""
    lower = name.lower()
    if lower == "title":
        return 0
    if lower.startswith("heading"):
        digits = "".join(ch for ch in lower if ch.isdigit())
        return int(digits) if digits else 1
    # Outline level set directly on the paragraph (common in converted docs)
    ppr = paragraph._p.pPr
    if ppr is not None:
        outline = ppr.find(qn("w:outlineLvl"))
        if outline is not None:
            try:
                return int(outline.get(qn("w:val"))) + 1
            except (TypeError, ValueError):
                return None
    return None


def _is_list_item(paragraph: Paragraph) -> bool:
    ppr = paragraph._p.pPr
    if ppr is not None and ppr.numPr is not None:
        return True
    name = (paragraph.style.name if paragraph.style is not None else "") or ""
    return "list" in name.lower()


def _row_values(row) -> list[str]:
    values, previous_tc = [], None
    for cell in row.cells:
        if cell._tc is previous_tc:  # merged cell repeated by python-docx
            continue
        previous_tc = cell._tc
        values.append(" ".join(cell.text.split()))
    return values


def extract_docx(filename: str, data: bytes):
    document_id = sha256(data).hexdigest()[:12]
    report = IngestionReport(document_name=filename, file_type="docx")
    document = Document(BytesIO(data))
    chunks: list[EvidenceChunk] = []

    heading_stack: list[tuple[int, str]] = []
    state = {"doc_paragraph": 0, "section_paragraph": 0, "table": 0}

    def section_path() -> str | None:
        return " > ".join(text for _, text in heading_stack) or None

    def add_paragraph(paragraph: Paragraph):
        state["doc_paragraph"] += 1
        text = " ".join(paragraph.text.split())
        if not text:
            return
        level = _heading_level(paragraph)
        if level is not None:
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            heading_stack.append((level, text))
            state["section_paragraph"] = 0
        state["section_paragraph"] += 1
        section = section_path()

        # Consecutive list items are one record (a list is one answer). If the list
        # is introduced by "...at least:" the items join that paragraph.
        if level is None and _is_list_item(paragraph) and chunks:
            prev = chunks[-1]
            same_section = prev.heading == section and prev.metadata.get("kind") in ("paragraph", "list")
            contiguous = state.get("last_doc_paragraph") == state["doc_paragraph"] - 1
            if same_section and contiguous and (prev.metadata.get("kind") == "list" or prev.text.endswith(":")):
                first = prev.location.paragraph
                sep = " " if prev.text.endswith(":") and prev.metadata.get("kind") != "list" else "; "
                new_text = f"{prev.text}{sep}{text}"
                label = f"Section '{heading_stack[-1][1]}', paragraphs {first}-{state['section_paragraph']}" \
                    if heading_stack else f"Paragraphs {prev.location.doc_paragraph}-{state['doc_paragraph']}"
                chunks[-1] = dataclasses.replace(
                    prev, text=new_text,
                    location=dataclasses.replace(prev.location, label=label),
                    identifiers=tuple(sorted(identifier_set(new_text))),
                    metadata={**prev.metadata, "kind": "list"},
                )
                state["last_doc_paragraph"] = state["doc_paragraph"]
                return
        label = (f"Section '{heading_stack[-1][1]}', paragraph {state['section_paragraph']}"
                 if heading_stack else f"Paragraph {state['doc_paragraph']}")
        chunks.append(EvidenceChunk(
            id=f"{document_id}:docx:p{state['doc_paragraph']}",
            document_name=filename,
            file_type="docx",
            text=text,
            heading=section,
            location=SourceLocation(label=label, section=section,
                                    paragraph=state["section_paragraph"],
                                    doc_paragraph=state["doc_paragraph"]),
            identifiers=tuple(sorted(identifier_set(text))),
            metadata={"kind": "heading" if level is not None else ("list" if _is_list_item(paragraph) else "paragraph")},
        ))
        state["last_doc_paragraph"] = state["doc_paragraph"]

    def add_table(table: Table, prefix: str = ""):
        state["table"] += 1
        report.tables += 1
        table_number = state["table"]
        section = section_path()
        rows = list(table.rows)
        header = _row_values(rows[0]) if rows else []
        use_header = len(header) >= 2 and sum(bool(h) for h in header) >= 2
        for row_number, row in enumerate(rows, start=1):
            values = _row_values(row)
            if not any(values):
                continue
            if use_header and row_number > 1:
                parts = [f"{header[i]}: {v or '(blank)'}" if i < len(header) and header[i] else v
                         for i, v in enumerate(values)]
            else:
                parts = values
            text = " | ".join(p for p in parts if p)
            where = f"Table {table_number}, row {row_number}"
            if prefix:
                label = f"{prefix} > nested {where}"
            else:
                label = f"Section '{heading_stack[-1][1]}', {where}" if heading_stack else where
            chunks.append(EvidenceChunk(
                id=f"{document_id}:docx:t{table_number}:r{row_number}",
                document_name=filename,
                file_type="docx",
                text=text,
                heading=section,
                location=SourceLocation(label=label, section=section,
                                        table=table_number, row=row_number),
                identifiers=tuple(sorted(identifier_set(text))),
                metadata={"kind": "header" if (row_number == 1 and use_header) else "table_row"},
            ))
            # Nested tables inside this row's cells (merged cells repeat, so dedupe)
            seen_cells: list = []
            for cell in row.cells:
                if any(cell._tc is tc for tc in seen_cells):
                    continue
                seen_cells.append(cell._tc)
                for inner in cell.tables:
                    add_table(inner, prefix=label)

    for block in _iter_blocks(document.element.body, document):
        if isinstance(block, Paragraph):
            add_paragraph(block)
        else:
            add_table(block)

    report.records = len(chunks)
    if not chunks:
        report.warnings.append("No text found in the document body.")
    return chunks, report
