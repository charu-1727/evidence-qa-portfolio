"""XLSX extraction: one record per row, every value labelled with its header.

A spreadsheet of controls is a table of records, not prose. Each data row
becomes one citable record such as

    Nr. (A): 5.1 | Topic (C): Policies for information security | ...
    | Implemented in our organisation (Yes/No) (H): (blank)

Design notes
- The header row is detected in the first 30 rows (it is rarely row 1 in real
  registers). A sub-header row directly below it that only holds hints such as
  "(Yes/No)" is folded into the header text instead of becoming a record.
- Blank cells under a header are written as "(blank)". Blank is evidence:
  "Is 5.1 implemented?" must be answered "not stated", and the model can only
  see that if the empty field is visible.
- Merged ranges are forward-filled (a category merged over 10 rows applies to
  each of them).
- Formula cells use the cached value. If the file was written by a script and
  has no cached value, the formula text is kept and flagged in the report
  rather than silently dropped.
- OOXML escapes such as "top_x0002_ic" are cleaned.
"""

from __future__ import annotations

import re
from hashlib import sha256
from io import BytesIO

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from evidence_qa.identifiers import identifier_set
from evidence_qa.models import EvidenceChunk, IngestionReport, SourceLocation
from evidence_qa.textutil import clean_cell_text

HEADER_TERMS = (
    "control", "description", "topic", "chapter", "applicable", "implemented", "owner",
    "status", "justification", "name", "id", "requirement", "question", "answer", "response",
    "evidence", "risk", "frequency", "comment", "category", "domain", "reference", "nr",
)
READ_ONLY_THRESHOLD_BYTES = 20 * 1024 * 1024


def _text(value) -> str:
    if value is None:
        return ""
    if hasattr(value, "isoformat"):
        return value.isoformat()[:10] if hasattr(value, "hour") and not (value.hour or value.minute) else value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return clean_cell_text(str(value))


def _grid(values_ws, formulas_ws, report: IngestionReport):
    """Return {row: {col: text}} with merged cells filled and formulas flagged."""
    grid: dict[int, dict[int, str]] = {}
    for row in values_ws.iter_rows():
        for cell in row:
            text = _text(cell.value)
            if not text and formulas_ws is not None:
                formula = formulas_ws.cell(row=cell.row, column=cell.column).value
                if isinstance(formula, str) and formula.startswith("="):
                    text = f"{formula} (formula; no cached value)"
                    report.formula_cells_without_value.append(
                        f"{values_ws.title}!{get_column_letter(cell.column)}{cell.row}"
                    )
            if text:
                grid.setdefault(cell.row, {})[cell.column] = text
    merged = getattr(values_ws, "merged_cells", None)
    if merged is not None:
        for merged_range in merged.ranges:
            top_value = grid.get(merged_range.min_row, {}).get(merged_range.min_col)
            if not top_value:
                continue
            vertical = merged_range.max_row > merged_range.min_row
            for r in range(merged_range.min_row, merged_range.max_row + 1):
                for c in range(merged_range.min_col, merged_range.max_col + 1):
                    # Fill vertically merged cells (categories). Horizontal merges
                    # (titles) would only duplicate the same text in one row.
                    if vertical and c == merged_range.min_col:
                        grid.setdefault(r, {}).setdefault(c, top_value)
    return grid


def _find_header(grid: dict[int, dict[int, str]]):
    best = None
    for row_number in sorted(grid)[:30]:
        cells = grid[row_number]
        if len(cells) < 3:
            continue
        values = [v.lower() for v in cells.values()]
        # Header cells are short labels, not sentences or numbers.
        if sum(len(v) > 60 for v in values) > len(values) / 2:
            continue
        hints = sum(any(term in v.split() or term in v for term in HEADER_TERMS) for v in values)
        numeric = sum(v.replace(".", "").isdigit() for v in values)
        score = hints * 100 + len(cells) - numeric * 50
        if best is None or score > best[0]:
            best = (score, row_number)
    if best is None or best[0] < 100:
        return None, {}
    header_row = best[1]
    headers = dict(grid[header_row])
    # Fold a hint-only sub-header row, e.g. "(Yes/No)", into the header text.
    below = grid.get(header_row + 1, {})
    if below and all(v.startswith("(") and v.endswith(")") and len(v) < 30 for v in below.values()):
        for column, hint in below.items():
            headers[column] = f"{headers.get(column, '')} {hint}".strip()
        return (header_row, header_row + 1), headers
    return (header_row, header_row), headers


def extract_xlsx(filename: str, data: bytes):
    document_id = sha256(data).hexdigest()[:12]
    report = IngestionReport(document_name=filename, file_type="xlsx")
    read_only = len(data) > READ_ONLY_THRESHOLD_BYTES
    if read_only:
        report.warnings.append("Large workbook: merged-cell filling disabled (read-only mode).")
    values_wb = load_workbook(BytesIO(data), read_only=read_only, data_only=True)
    formulas_wb = None if read_only else load_workbook(BytesIO(data), read_only=False, data_only=False)
    chunks: list[EvidenceChunk] = []

    try:
        for sheet in values_wb.worksheets:
            report.sheets.append(sheet.title)
            if getattr(sheet, "sheet_state", "visible") != "visible":
                report.hidden_sheets.append(sheet.title)
            formulas_ws = formulas_wb[sheet.title] if formulas_wb is not None else None
            grid = _grid(sheet, formulas_ws, report)
            header_rows, headers = _find_header(grid)
            header_first, header_last = header_rows or (None, None)
            header_cols = sorted(headers)

            for row_number in sorted(grid):
                cells = grid[row_number]
                if header_first is not None and header_first <= row_number <= header_last:
                    kind = "header"
                elif header_first is not None and row_number > header_last:
                    kind = "record"
                else:
                    kind = "preamble"

                parts = []
                if kind == "record":
                    for column in sorted(set(header_cols) | set(cells)):
                        letter = get_column_letter(column)
                        value = cells.get(column, "")
                        name = headers.get(column)
                        if name:
                            parts.append(f"{name} ({letter}): {value or '(blank)'}")
                        elif value:
                            parts.append(f"{letter}: {value}")
                    columns = sorted(set(header_cols) | set(cells))
                else:
                    for column in sorted(cells):
                        parts.append(f"{get_column_letter(column)}: {cells[column]}")
                    columns = sorted(cells)
                if kind == "record" and not any(cells.get(c) for c in cells):
                    continue

                # Identifiers in an ID-like column (or the first column) *label* the row.
                label_ids: set[str] = set()
                if kind == "record":
                    first_col = min(cells)
                    for column, value in cells.items():
                        name = (headers.get(column) or "").casefold()
                        if column == first_col or re.search(r"\b(id|nr|no|number|ref|reference|#)\b", name):
                            label_ids |= identifier_set(value)

                first, last = get_column_letter(columns[0]), get_column_letter(columns[-1])
                cell_range = f"{first}{row_number}" if first == last else f"{first}{row_number}:{last}{row_number}"
                text = " | ".join(parts)
                chunks.append(EvidenceChunk(
                    id=f"{document_id}:xlsx:{sheet.title}:r{row_number}",
                    document_name=filename,
                    file_type="xlsx",
                    text=text,
                    heading=f"Sheet {sheet.title}",
                    location=SourceLocation(label=f"Sheet '{sheet.title}', {cell_range}",
                                            sheet=sheet.title, cell_range=cell_range, row=row_number),
                    identifiers=tuple(sorted(identifier_set(" ".join(cells.values())))),
                    metadata={"kind": kind, "header_row": header_first, "labels": sorted(label_ids),
                              "hidden_sheet": sheet.title in report.hidden_sheets},
                ))
    finally:
        values_wb.close()
        if formulas_wb is not None:
            formulas_wb.close()

    if report.formula_cells_without_value:
        cells = report.formula_cells_without_value
        report.warnings.append(
            f"{len(cells)} formula cell(s) have no cached value (file saved by a script?). "
            f"Their formulas are indexed, not their results: {', '.join(cells[:10])}"
            + (" ..." if len(cells) > 10 else "")
        )
    if report.hidden_sheets:
        report.warnings.append(f"Hidden sheet(s) were indexed: {', '.join(report.hidden_sheets)}")
    report.records = len(chunks)
    return chunks, report
