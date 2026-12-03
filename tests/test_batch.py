import csv
import io
import time

import pytest
from conftest import ScriptedProvider

from evidence_qa import service as service_module
from evidence_qa.service import EvidenceService


def _questions_csv(questions):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["ref", "question"])
    for i, q in enumerate(questions):
        w.writerow([f"R{i}", q])
    return buf.getvalue().encode()


def _wait(svc, job_id, statuses=("done", "failed", "cancelled"), timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        st = svc.job_status(job_id, include_rows=True)
        if st["status"] in statuses:
            return st
        time.sleep(0.05)
    raise AssertionError("job did not finish")


@pytest.fixture
def svc(tmp_path, monkeypatch, fixtures_dir):
    fake = ScriptedProvider(max_concurrency=4)
    monkeypatch.setattr(service_module, "build_provider", lambda *a, **k: fake)
    s = EvidenceService(tmp_path)
    doc = s.ingest("change_policy.docx", (fixtures_dir / "change_policy.docx").read_bytes())
    s.fake, s.doc_id = fake, doc["id"]
    return s


def test_batch_preserves_order_dedupes_and_keeps_columns(svc):
    qs = ["Who owns Atlas?", "who owns atlas", "What was the 2025 revenue?", "", "Who approves emergency changes?"]
    job_id = svc.create_job(svc.doc_id, "q.csv", _questions_csv(qs), "fake")
    st = _wait(svc, job_id)
    assert st["status"] == "done"
    assert [r["question"] for r in st["rows"]] == qs
    assert st["unique_questions"] == 3
    assert svc.fake.calls == 3  # duplicate answered once, blank never sent
    assert st["rows"][3]["status"] == "error"
    data, _ = svc.export(job_id, "csv")
    rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
    assert rows[0]["ref"] == "R0" and rows[0]["status"] == "answered" and rows[0]["citations"]


def test_cancel_then_resume_finishes_without_redoing_work(svc):
    svc.fake.delay = 0.15
    svc.fake.max_concurrency = 1
    qs = [f"Who owns system number {i}?" for i in range(12)]
    job_id = svc.create_job(svc.doc_id, "q.csv", _questions_csv(qs), "fake", concurrency=1)
    time.sleep(0.5)
    svc.cancel_job(job_id)
    st = _wait(svc, job_id, statuses=("cancelled",))
    time.sleep(0.4)
    done_before = svc.job_status(job_id)["done"]
    assert 0 < done_before < 12
    calls_before = svc.fake.calls
    svc.fake.delay = 0
    svc.resume_job(job_id)
    st = _wait(svc, job_id)
    assert st["status"] == "done" and st["done"] == 12
    assert svc.fake.calls - calls_before == 12 - done_before  # only the missing rows


def test_jobs_survive_a_restart(svc, tmp_path):
    job_id = svc.create_job(svc.doc_id, "q.csv", _questions_csv(["Who owns Atlas?"]), "fake")
    _wait(svc, job_id)
    fresh = EvidenceService(tmp_path)  # new process, same data dir
    st = fresh.job_status(job_id, include_rows=True)
    assert st["done"] == 1 and st["rows"][0]["result"]["status"] == "answered"
    assert fresh.index(svc.doc_id).chunks  # index rebuilt from the stored file


def test_export_neutralises_spreadsheet_formulas(svc):
    svc.fake.reply = lambda q, recs: {"status": "not_found", "answer": "=HYPERLINK(\"http://x\")", "citations": []}
    qs = ["=cmd|' /C calc'!A0"]
    job_id = svc.create_job(svc.doc_id, "q.csv", _questions_csv(qs), "fake")
    _wait(svc, job_id)
    data, _ = svc.export(job_id, "csv")
    text = data.decode("utf-8-sig")
    assert "'=cmd" in text and ",=cmd" not in text
    xlsx, _ = svc.export(job_id, "xlsx")
    assert xlsx[:2] == b"PK"


def test_bad_question_files_are_rejected(svc):
    with pytest.raises(ValueError, match="question"):
        svc.create_job(svc.doc_id, "q.csv", b"a,b\n1,2\n", "fake")
    with pytest.raises(ValueError):
        svc.create_job(svc.doc_id, "q.txt", b"question\nhi\n", "fake")
