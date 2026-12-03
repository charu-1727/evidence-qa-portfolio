"""Reading question files and writing answer exports."""

from __future__ import annotations

import csv
import io
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font

from evidence_qa.textutil import normalize_question, spreadsheet_safe

QUESTION_HEADERS = ("question", "questions", "query", "question text")
MAX_QUESTIONS = 2000


def read_questions(filename: str, data: bytes) -> list[dict]:
    """Return [{idx, question, qkey, source}] preserving every input column."""
    if not data:
        raise ValueError("The question file is empty.")
    suffix = Path(filename).suffix.lower()
    if suffix == ".csv":
        text = data.decode("utf-8-sig", errors="replace")
        reader = csv.reader(io.StringIO(text))
        table = [row for row in reader]
    elif suffix == ".xlsx":
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            ws = wb.worksheets[0]
            table = [["" if v is None else str(v) for v in row] for row in ws.iter_rows(values_only=True)]
        finally:
            wb.close()
    else:
        raise ValueError("Questions must be a CSV or XLSX file.")
    table = [row for row in table if any(str(c).strip() for c in row)]
    if len(table) < 2:
        raise ValueError("The question file needs a header row and at least one question.")
    header = [str(h).strip() for h in table[0]]
    matches = [i for i, h in enumerate(header) if h.casefold() in QUESTION_HEADERS]
    if not matches:
        if len(header) == 1:
            matches = [0]  # single unnamed column: treat as questions
        else:
            raise ValueError("Add a column named 'question'.")
    col = matches[0]
    rows = []
    for idx, row in enumerate(table[1:]):
        row = list(row) + [""] * (len(header) - len(row))
        question = str(row[col]).strip()
        source = {header[i] or f"column_{i + 1}": row[i] for i in range(len(header))}
        rows.append({"idx": idx, "question": question, "qkey": normalize_question(question), "source": source})
    if len(rows) > MAX_QUESTIONS:
        raise ValueError(f"At most {MAX_QUESTIONS} questions per batch.")
    return rows


def export_rows(job: dict, rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        res = r.get("result") or {}
        cites = res.get("citations") or []
        timings = res.get("timings_ms") or {}
        record = dict(r["source"])
        record.update({
            "row": r["idx"] + 2,
            "status": res.get("status", "pending"),
            "answer": res.get("answer", ""),
            "citations": " ; ".join(f"{c['document']} — {c['location']}" for c in cites),
            "supporting_quotes": " ; ".join(c.get("quote", "") for c in cites),
            "quotes_verified": " ; ".join("yes" if c.get("verified") else "no" for c in cites),
            "model_answer_unverified": res.get("model_answer", "") if res.get("status") == "needs_review" else "",
            "notes": " ; ".join(res.get("notes") or []),
            "retrieved_locations": " ; ".join(f"{h['location']}" for h in res.get("retrieved") or []),
            "latency_ms": timings.get("total", ""),
            "retrieval_ms": timings.get("retrieval", ""),
            "generation_ms": timings.get("generation", ""),
            "from_cache": "yes" if r.get("from_cache") else "",
            "provider": res.get("provider", job.get("provider", "")),
            "model": res.get("model", job.get("model", "")),
            "error": res.get("error", ""),
        })
        out.append({k: spreadsheet_safe(v) for k, v in record.items()})
    return out


def to_csv(records: list[dict]) -> bytes:
    if not records:
        return b""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(records[0].keys()))
    writer.writeheader()
    writer.writerows(records)
    return buf.getvalue().encode("utf-8-sig")


def to_xlsx(records: list[dict], summary: dict) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Answers"
    if records:
        headers = list(records[0].keys())
        ws.append(headers)
        for cell in ws[1]:
            cell.font = Font(bold=True)
        for rec in records:
            ws.append([rec.get(h, "") for h in headers])
        for column in ws.columns:
            letter = column[0].column_letter
            name = column[0].value or ""
            ws.column_dimensions[letter].width = 60 if name in ("answer", "supporting_quotes", "question") else 22
            for cell in column[1:]:
                cell.alignment = Alignment(wrap_text=True, vertical="top")
        ws.freeze_panes = "A2"
    info = wb.create_sheet("Run summary")
    for key, value in summary.items():
        info.append([key, spreadsheet_safe(str(value))])
    info.column_dimensions["A"].width = 28
    info.column_dimensions["B"].width = 60
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
