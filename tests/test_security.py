"""Security regression tests for the local FastAPI app.

Covers: TrustedHostMiddleware, CSRF origin check, upload size limit,
bbox validation, and negative-offset rejection.
"""

from __future__ import annotations

import importlib
import os
import zipfile
from io import BytesIO

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("security_data")
    os.environ["DATA_DIR"] = str(tmp)
    os.environ["PORT"] = "8000"
    from evidence_qa import api
    importlib.reload(api)
    with TestClient(api.app, base_url="http://localhost:8000", raise_server_exceptions=False) as c:
        yield c
    os.environ.pop("DATA_DIR", None)


@pytest.fixture(scope="module")
def uploaded_pdf(client):
    from pathlib import Path
    fixtures = Path(__file__).resolve().parents[1] / "eval" / "fixtures"
    pdf = (fixtures / "vendor_report.pdf").read_bytes()
    resp = client.post("/api/documents", files={"file": ("vendor_report.pdf", pdf)})
    assert resp.status_code == 200
    return resp.json()["id"]


# ---------------------------------------------------------------------------
# TrustedHostMiddleware
# ---------------------------------------------------------------------------

def test_trusted_host_accepts_localhost(client):
    r = client.get("/api/health", headers={"host": "localhost"})
    assert r.status_code == 200


def test_trusted_host_accepts_loopback_ip(client):
    r = client.get("/api/health", headers={"host": "127.0.0.1"})
    assert r.status_code == 200


def test_trusted_host_rejects_external_hostname(client):
    r = client.get("/api/health", headers={"host": "evil.example.com"})
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# CSRF origin check
# ---------------------------------------------------------------------------

def test_csrf_allows_no_origin_cli_request(client):
    r = client.get("/api/health")
    assert r.status_code == 200


def test_csrf_allows_same_origin_post(client):
    r = client.post(
        "/api/documents",
        files={"file": ("empty.pdf", b"%PDF-1.4 garbage")},
        headers={"origin": "http://localhost:8000"},
    )
    # 400 or 422 from parsing is fine — we just need it to pass the CSRF check (not 403)
    assert r.status_code != 403


def test_csrf_blocks_cross_origin_post(client):
    r = client.post(
        "/api/documents",
        files={"file": ("x.pdf", b"data")},
        headers={"origin": "http://evil.example.com"},
    )
    assert r.status_code == 403


def test_csrf_blocks_cross_origin_job_cancel(client, uploaded_pdf):
    r = client.post(
        "/api/jobs/nonexistent/cancel",
        headers={"origin": "http://attacker.com"},
    )
    assert r.status_code == 403


# ---------------------------------------------------------------------------
# Upload size limit
# ---------------------------------------------------------------------------

def test_oversized_upload_rejected(client, monkeypatch):
    from evidence_qa import api
    monkeypatch.setattr(api, "MAX_UPLOAD", 100)  # 100-byte limit for the test
    big = b"x" * 101
    r = client.post("/api/documents", files={"file": ("big.pdf", big)})
    assert r.status_code == 413


# ---------------------------------------------------------------------------
# Zip expansion guard (ingestion layer)
# ---------------------------------------------------------------------------

def test_zip_bomb_rejected(monkeypatch):
    from evidence_qa import ingestion
    monkeypatch.setattr(ingestion, "MAX_ZIP_EXPANDED", 500)  # 500-byte limit
    # Build a valid zip with one entry that expands to > 500 bytes
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", b"a" * 1000)
    data = buf.getvalue()
    # Must start with PK (valid zip) and claim to be DOCX
    assert data.startswith(b"PK")
    with pytest.raises(ValueError, match="limit"):
        ingestion.extract_document("test.docx", data)


# ---------------------------------------------------------------------------
# Request validation: bbox and offset
# ---------------------------------------------------------------------------

def test_malformed_bbox_returns_400(client, uploaded_pdf):
    r = client.get(f"/api/documents/{uploaded_pdf}/page/1.png",
                   params={"bbox": "0,0,notanumber,100"})
    assert r.status_code == 400


def test_negative_offset_returns_400(client, uploaded_pdf):
    r = client.get(f"/api/documents/{uploaded_pdf}/records", params={"offset": -1})
    assert r.status_code == 400


def test_valid_records_offset_works(client, uploaded_pdf):
    r = client.get(f"/api/documents/{uploaded_pdf}/records", params={"offset": 0})
    assert r.status_code == 200


# ---------------------------------------------------------------------------
# Error message sanitisation
# ---------------------------------------------------------------------------

def test_unexpected_exception_does_not_leak_traceback(client):
    """A corrupt file must return a generic 422, not a raw exception string."""
    # A file that passes the PK check but is corrupt DOCX
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", b"<broken xml")
    corrupt_docx = buf.getvalue()
    r = client.post("/api/documents", files={"file": ("corrupt.docx", corrupt_docx)})
    assert r.status_code in (400, 422)
    body = r.text
    assert "Traceback" not in body
    assert "File \"/" not in body
