"""Build question sets from the public ISO 27001 SoA template (CC BY 4.0, ICT Institute).

soa_workload_150.csv   the batch workload: 60 topic + 60 requirement lookups by
                       control number, 30 "is it implemented?" (cells are blank,
                       so the only correct answer is not_found).
soa_generalisation_50.csv  harder: 30 questions with NO control number (the
                       model must find the control from its wording) and 20
                       lookups written in Annex A notation (A.5.x) while the
                       sheet uses bare numbers.
Gold labels come from the workbook cells, written before any model run.
"""

from __future__ import annotations

import csv
import random
import re
from pathlib import Path

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
WORKBOOK = ROOT / "sample_data" / "Statement of applicability ISO27001-2022.xlsx"
OUT = ROOT / "eval" / "questions"
FIELDS = ["question_id", "question", "expected_status", "gold_evidence", "expected_answer", "category", "notes"]
STOP = set("shall should with that this from into their other which information security the and for are be of to".split())


def key_term(text: str, avoid: str) -> str:
    """A distinctive word from the requirement text, used as a loose answer check."""
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z-]{6,}", text) if w.lower() not in STOP
             and w.lower() not in avoid.lower()]
    return max(words, key=len) if words else ""


def main():
    wb = load_workbook(WORKBOOK, data_only=True)
    ws = wb["ISO 27001 SoA"]
    controls = []
    for row in ws.iter_rows(min_row=8, values_only=True):
        nr, chapter, topic, control = row[:4]
        if nr and topic and control:
            controls.append((str(nr).strip(), str(topic).replace("_x0002_", "").strip(),
                             " ".join(str(control).replace("_x0002_", "").split())))
    first60 = controls[:60]
    rows = []
    for i, (nr, topic, control) in enumerate(first60, 1):
        rows.append([f"T{i:03d}", f"What is the topic of ISO 27001 control {nr}?", "answered",
                     f"Nr. (A): {nr} |", topic, "topic_lookup", ""])
    for i, (nr, topic, control) in enumerate(first60, 1):
        rows.append([f"Q{i:03d}", f"What does control {nr} require?", "answered",
                     f"Nr. (A): {nr} |", key_term(control, f"control {nr} require"), "requirement_lookup",
                     "answer hint is one distinctive word of the requirement"])
    for i, (nr, topic, control) in enumerate(first60[::2], 1):
        rows.append([f"I{i:03d}", f"Has control {nr} been implemented in our organisation?", "not_found",
                     "", "", "blank_implementation", "Implemented cell is blank in the template"])
    with (OUT / "soa_workload_150.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(FIELDS)
        w.writerows(rows)

    rng = random.Random(27001)
    later = controls[60:]
    para = rng.sample(later, 30)
    gen = []
    for i, (nr, topic, control) in enumerate(para, 1):
        gen.append([f"P{i:03d}", f"Which ISO 27001 control covers {topic[0].lower() + topic[1:]}?", "answered",
                    f"Nr. (A): {nr} |", nr, "no_identifier", "question names the topic, not the number"])
    annex = rng.sample(controls, 20)
    for i, (nr, topic, control) in enumerate(annex, 1):
        gen.append([f"A{i:03d}", f"What is the topic of Annex A control A.{nr}?", "answered",
                    f"Nr. (A): {nr} |", topic, "annex_a_notation", "sheet stores bare numbers"])
    with (OUT / "soa_generalisation_50.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(FIELDS)
        w.writerows(gen)
    print(f"{len(rows)} workload questions, {len(gen)} generalisation questions from {len(controls)} controls")


if __name__ == "__main__":
    main()
