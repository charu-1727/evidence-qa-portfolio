"""HTTP API + static UI. Run with:  python -m evidence_qa  (or `make run`)."""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

load_dotenv()
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")

from evidence_qa.llm.base import ProviderError
from evidence_qa.llm.registry import default_provider_name, describe_presets
from evidence_qa.service import EvidenceService
from evidence_qa.viewer import render_pdf_page

WEB = Path(__file__).parent / "web"
service = EvidenceService()

MAX_UPLOAD = 50 * 1024 * 1024  # bytes; matches ingestion.MAX_BYTES

_PORT = int(os.getenv("PORT", "8000"))
_ALLOWED_ORIGINS: frozenset[str] = frozenset({
    f"http://localhost:{_PORT}",
    f"http://127.0.0.1:{_PORT}",
})
_ALLOWED_HOSTS = [h.strip() for h in os.getenv("ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")]

log = logging.getLogger("evidence_qa")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    service.resume_unfinished()  # a restart continues interrupted batches
    yield


app = FastAPI(title="Evidence QA", version="2.0", lifespan=lifespan)


@app.middleware("http")
async def _csrf(request: Request, call_next):
    """Block cross-origin state-changing requests from browsers.

    CLI tools and curl do not send an Origin header and pass through.
    Browser requests from http://localhost:{PORT} or http://127.0.0.1:{PORT}
    are accepted; any other origin is rejected with 403.
    """
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        origin = request.headers.get("origin")
        if origin is not None and origin not in _ALLOWED_ORIGINS:
            return JSONResponse({"detail": "Cross-origin request not allowed"}, status_code=403)
    return await call_next(request)


# TrustedHostMiddleware is added last so it wraps everything and runs first.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=_ALLOWED_HOSTS, www_redirect=False)


class AskBody(BaseModel):
    document_id: str
    question: str
    provider: str | None = None
    model: str | None = None


def _bad_request(exc: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


@app.get("/")
def home():
    return FileResponse(WEB / "index.html")


@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/api/providers")
def providers():
    return {"default": default_provider_name(), "providers": describe_presets(),
            "embeddings": os.getenv("EMBEDDINGS", "none")}


@app.post("/api/documents")
async def upload_document(file: UploadFile = File(...)):
    data = await file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, f"File exceeds the {MAX_UPLOAD // (1024 * 1024)} MB limit")
    try:
        return service.ingest(file.filename or "document", data)
    except ValueError as exc:
        raise _bad_request(exc)
    except Exception:
        log.exception("Unexpected error ingesting %s", file.filename)
        raise HTTPException(422, "Could not read this file: the format may be unsupported or the file is corrupt")


@app.get("/api/documents")
def list_documents():
    return service.store.list_documents()


@app.get("/api/documents/{doc_id}")
def get_document(doc_id: str):
    doc = service.store.get_document(doc_id)
    if not doc:
        raise HTTPException(404, "Unknown document")
    doc.pop("path", None)
    return doc


@app.get("/api/documents/{doc_id}/records")
def document_records(doc_id: str, limit: int = 50, offset: int = 0):
    if offset < 0:
        raise HTTPException(400, "offset must be non-negative")
    try:
        return service.records(doc_id, limit=min(limit, 500), offset=offset)
    except KeyError:
        raise HTTPException(404, "Unknown document")


@app.get("/api/documents/{doc_id}/page/{page}.png")
def page_image(doc_id: str, page: int, quote: str = "", bbox: str = ""):
    doc = service.store.get_document(doc_id)
    if not doc or doc["file_type"] != "pdf":
        raise HTTPException(404, "Not a PDF document")
    box = None
    if bbox.count(",") == 3:
        try:
            box = tuple(float(v) for v in bbox.split(","))
        except ValueError:
            raise HTTPException(400, "bbox must be four comma-separated numbers")
    try:
        png = render_pdf_page(Path(doc["path"]).read_bytes(), page, quote=quote, bbox=box)
    except ValueError as exc:
        raise _bad_request(exc)
    return Response(png, media_type="image/png")


@app.post("/api/ask")
def ask(body: AskBody):
    try:
        return service.ask(body.document_id, body.question, body.provider, body.model)
    except KeyError as exc:
        raise HTTPException(404, str(exc))
    except (ValueError, ProviderError) as exc:
        raise _bad_request(exc)


@app.post("/api/jobs")
async def create_job(document_id: str = Form(...), provider: str = Form(""), model: str = Form(""),
                     concurrency: int | None = Form(None), file: UploadFile = File(...)):
    data = await file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, f"File exceeds the {MAX_UPLOAD // (1024 * 1024)} MB limit")
    try:
        job_id = service.create_job(document_id, file.filename or "questions.csv", data,
                                    provider or None, model or None, concurrency)
    except KeyError as exc:
        raise HTTPException(404, str(exc))
    except (ValueError, ProviderError) as exc:
        raise _bad_request(exc)
    return service.job_status(job_id)


@app.get("/api/jobs")
def list_jobs(document_id: str | None = None):
    return service.store.list_jobs(document_id)


@app.get("/api/jobs/{job_id}")
def job(job_id: str, rows: bool = False):
    try:
        return service.job_status(job_id, include_rows=rows)
    except KeyError:
        raise HTTPException(404, "Unknown job")


@app.post("/api/jobs/{job_id}/cancel")
def cancel(job_id: str):
    service.cancel_job(job_id)
    return service.job_status(job_id)


@app.post("/api/jobs/{job_id}/resume")
def resume(job_id: str):
    try:
        service.resume_job(job_id)
    except KeyError:
        raise HTTPException(404, "Unknown job")
    return service.job_status(job_id)


@app.get("/api/jobs/{job_id}/export.{fmt}")
def export(job_id: str, fmt: str):
    if fmt not in ("csv", "xlsx"):
        raise HTTPException(400, "csv or xlsx")
    try:
        data, media = service.export(job_id, fmt)
    except KeyError:
        raise HTTPException(404, "Unknown job")
    return Response(data, media_type=media,
                    headers={"Content-Disposition": f'attachment; filename="answers_{job_id}.{fmt}"'})


@app.exception_handler(ProviderError)
def provider_error(_request, exc: ProviderError):
    return JSONResponse(status_code=502, content={"detail": str(exc)})
