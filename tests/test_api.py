import time

from fastapi.testclient import TestClient


def test_upload_ask_batch_export_and_page_render(tmp_path, monkeypatch, fixtures_dir):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    import importlib

    from evidence_qa import api
    importlib.reload(api)
    with TestClient(api.app, base_url="http://localhost") as client:
        pdf = (fixtures_dir / "vendor_report.pdf").read_bytes()
        doc = client.post("/api/documents", files={"file": ("vendor_report.pdf", pdf)}).json()
        assert doc["records"] > 10 and doc["report"]["pages_without_text"] == [5]

        r = client.post("/api/ask", json={"document_id": doc["id"], "provider": "extractive",
                                          "question": "How quickly are confirmed incidents reported to customers?"}).json()
        assert r["status"] == "answered" and r["citations"][0]["location_detail"]["page"] == 1

        png = client.get(f"/api/documents/{doc['id']}/page/1.png", params={"quote": r["citations"][0]["quote"]})
        assert png.status_code == 200 and png.content[:4] == b"\x89PNG"

        job = client.post("/api/jobs", data={"document_id": doc["id"], "provider": "extractive"},
                          files={"file": ("q.csv", b"question\nWhat protects data in transit?\nWhat is the revenue?\n")}).json()
        for _ in range(100):
            st = client.get(f"/api/jobs/{job['id']}").json()
            if st["status"] == "done":
                break
            time.sleep(0.05)
        assert st["done"] == 2
        assert client.get(f"/api/jobs/{job['id']}/export.xlsx").content[:2] == b"PK"

        bad = client.post("/api/documents", files={"file": ("x.docx", b"garbage")})
        assert bad.status_code == 400
        assert client.post("/api/ask", json={"document_id": doc["id"], "question": "q", "provider": "openai"}).status_code in (400, 502)
