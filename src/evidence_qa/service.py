"""Application service: documents, cached indexes, single answers and batch jobs.

Used by the HTTP API and by the evaluation CLI, so the numbers in
EVALUATION.md come from exactly the code path the UI uses.
"""

from __future__ import annotations

import hashlib
import logging
import os
import statistics
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

import numpy as np

from evidence_qa.batch_io import export_rows, read_questions, to_csv, to_xlsx
from evidence_qa.ingestion import extract_document
from evidence_qa.llm.registry import build_embedder, build_provider
from evidence_qa.prompt import PROMPT_VERSION
from evidence_qa.qa import answer_question
from evidence_qa.retrieval.index import EvidenceIndex
from evidence_qa.store import Store
from evidence_qa.textutil import normalize_question

log = logging.getLogger("evidence_qa")


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    k = (len(ordered) - 1) * pct / 100
    lo, hi = int(k), min(int(k) + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


class EvidenceService:
    def __init__(self, data_dir: str | Path | None = None):
        self.data_dir = Path(data_dir or os.getenv("DATA_DIR", "data"))
        self.store = Store(self.data_dir)
        self._indexes: dict[str, EvidenceIndex] = {}
        self._index_lock = threading.Lock()
        self._jobs: dict[str, threading.Event] = {}  # job_id -> cancel flag
        self._run_started: dict[str, float] = {}
        self._embedder = None
        self._embedder_checked = False

    # ---- documents --------------------------------------------------------------
    def ingest(self, filename: str, data: bytes) -> dict:
        doc_id = hashlib.sha256(data).hexdigest()[:16]
        existing = self.store.get_document(doc_id)
        chunks, report = extract_document(filename, data)
        file_type = Path(filename).suffix.lower().lstrip(".")
        doc = self.store.save_document(doc_id, filename, file_type, data, report.to_dict())
        with self._index_lock:
            self._indexes[doc_id] = self._build_index(doc_id, chunks)
        doc.pop("path", None)  # never expose server paths to the client
        doc["already_uploaded"] = existing is not None
        doc["records"] = len(chunks)
        doc["retrieval"] = "hybrid (BM25 + char n-gram" + (" + embeddings)" if self._indexes[doc_id].uses_embeddings else ")")
        return doc

    def embedder(self):
        if not self._embedder_checked:
            self._embedder_checked = True
            try:
                self._embedder = build_embedder()
            except Exception as exc:  # noqa: BLE001  # embeddings are optional; lexical still works
                log.warning("Embeddings disabled: %s", exc)
                self._embedder = None
        return self._embedder

    def _build_index(self, doc_id: str, chunks) -> EvidenceIndex:
        embedder = self.embedder()
        if embedder is None:
            return EvidenceIndex(chunks)
        model = getattr(embedder, "embed_model", None) or embedder.model
        cache = self.data_dir / "embeddings" / f"{doc_id}_{embedder.name}_{model.replace('/', '_').replace(':', '_')}.npy"
        try:
            if cache.exists():
                return EvidenceIndex(chunks, embedder=embedder, embeddings=np.load(cache))
            index = EvidenceIndex(chunks, embedder=embedder)
            cache.parent.mkdir(parents=True, exist_ok=True)
            np.save(cache, index.embeddings)
            return index
        except Exception as exc:  # noqa: BLE001
            log.warning("Embedding failed, falling back to lexical retrieval: %s", exc)
            return EvidenceIndex(chunks)

    def index(self, doc_id: str) -> EvidenceIndex:
        with self._index_lock:
            if doc_id in self._indexes:
                return self._indexes[doc_id]
        doc = self.store.get_document(doc_id)
        if doc is None:
            raise KeyError(f"Unknown document {doc_id}")
        chunks, _ = extract_document(doc["name"], Path(doc["path"]).read_bytes())
        idx = self._build_index(doc_id, chunks)
        with self._index_lock:
            self._indexes[doc_id] = idx
        return idx

    def records(self, doc_id: str, limit: int = 50, offset: int = 0) -> list[dict]:
        idx = self.index(doc_id)
        return [{"id": c.id, "location": c.location.label, "section": c.heading, "text": c.text}
                for c in idx.chunks[offset:offset + limit]]

    # ---- single question ------------------------------------------------------------
    def ask(self, doc_id: str, question: str, provider_name: str | None = None, model: str | None = None,
            use_cache: bool = False, provider=None) -> dict:
        provider = provider or build_provider(provider_name, model)
        qkey = normalize_question(question)
        if use_cache:
            hit = self.store.cached_answer(doc_id, provider.name, provider.model, PROMPT_VERSION, qkey)
            if hit:
                hit["from_cache"] = True
                return hit
        result = answer_question(question, self.index(doc_id), provider).to_dict()
        result["document_id"] = doc_id
        self.store.cache_answer(doc_id, provider.name, provider.model, PROMPT_VERSION, qkey, result)
        return result

    # ---- batch jobs ------------------------------------------------------------------
    def create_job(self, doc_id: str, questions_name: str, questions_data: bytes,
                   provider_name: str | None = None, model: str | None = None,
                   concurrency: int | None = None) -> str:
        if self.store.get_document(doc_id) is None:
            raise KeyError("Upload the evidence document first.")
        rows = read_questions(questions_name, questions_data)
        provider = build_provider(provider_name, model)  # fail fast on missing keys
        workers = max(1, min(int(concurrency or provider.max_concurrency), 32))
        job_id = self.store.create_job(doc_id, provider.name, provider.model, questions_name, rows, workers)
        self._start_thread(job_id)
        return job_id

    def _start_thread(self, job_id: str):
        cancel = threading.Event()
        self._jobs[job_id] = cancel
        threading.Thread(target=self._run_job, args=(job_id, cancel), daemon=True, name=f"job-{job_id}").start()

    def resume_unfinished(self):
        for job in self.store.unfinished_jobs():
            if job["id"] not in self._jobs:
                log.info("Resuming batch %s", job["id"])
                self._start_thread(job["id"])

    def resume_job(self, job_id: str):
        job = self.store.get_job(job_id)
        if job is None:
            raise KeyError(job_id)
        if job["id"] in self._jobs and not self._jobs[job_id].is_set():
            return
        self.store.update_job(job_id, status="queued", error=None)
        self._start_thread(job_id)

    def cancel_job(self, job_id: str):
        if job_id in self._jobs:
            self._jobs[job_id].set()
        self.store.update_job(job_id, status="cancelled", finished_at=time.time())

    def _run_job(self, job_id: str, cancel: threading.Event):
        job = self.store.get_job(job_id)
        started = time.perf_counter()
        self._run_started[job_id] = time.time()
        try:
            provider = build_provider(job["provider"], job["model"])
            index = self.index(job["doc_id"])
            self.store.update_job(job_id, status="running", started_at=job["started_at"] or time.time())
            pending = self.store.pending_rows(job_id)

            # Group identical questions: answer once, fill every row.
            by_key: dict[str, list[dict]] = {}
            for row in pending:
                if not row["question"]:
                    self.store.complete_row(job_id, row["idx"], {"status": "error", "error": "blank question",
                                                                 "question": ""}, False)
                    continue
                by_key.setdefault(row["qkey"], []).append(row)

            todo = []
            for qkey, rows in by_key.items():
                hit = self.store.cached_answer(job["doc_id"], provider.name, provider.model, PROMPT_VERSION, qkey)
                if hit:
                    for r in rows:
                        self.store.complete_row(job_id, r["idx"], hit, True)
                else:
                    todo.append((qkey, rows))

            def work(question: str) -> dict:
                try:
                    return answer_question(question, index, provider).to_dict()
                except Exception as exc:  # noqa: BLE001  # one bad row never stops the batch
                    return {"status": "error", "error": f"{type(exc).__name__}: {exc}", "question": question}

            executor = ThreadPoolExecutor(max_workers=job["concurrency"], thread_name_prefix=f"q-{job_id}")
            try:
                futures = {executor.submit(work, rows[0]["question"]): (qkey, rows) for qkey, rows in todo}
                remaining = set(futures)
                while remaining:
                    if cancel.is_set():
                        break
                    done, remaining = wait(remaining, timeout=0.5, return_when=FIRST_COMPLETED)
                    for future in done:
                        qkey, rows = futures[future]
                        result = future.result()
                        self.store.cache_answer(job["doc_id"], provider.name, provider.model, PROMPT_VERSION, qkey, result)
                        for i, r in enumerate(rows):
                            self.store.complete_row(job_id, r["idx"], result, i > 0)
            finally:
                # Never wait for queued work after a cancel/shutdown.
                executor.shutdown(wait=not cancel.is_set(), cancel_futures=True)

            final = "cancelled" if cancel.is_set() else "done"
            self.store.update_job(job_id, status=final, finished_at=time.time())
        except Exception as exc:
            log.exception("Batch %s failed", job_id)
            self.store.update_job(job_id, status="failed", error=str(exc), finished_at=time.time())
        finally:
            self.store.add_active_seconds(job_id, time.perf_counter() - started)
            self._run_started.pop(job_id, None)
            self._jobs.pop(job_id, None)

    def job_status(self, job_id: str, include_rows: bool = False) -> dict:
        job = self.store.get_job(job_id)
        if job is None:
            raise KeyError(job_id)
        rows = self.store.job_rows(job_id)
        counts: dict[str, int] = {}
        latencies, gen = [], []
        fresh_done = 0
        for r in rows:
            counts[r["status"]] = counts.get(r["status"], 0) + 1
            res = r["result"] or {}
            t = (res.get("timings_ms") or {})
            if r["status"] != "pending" and not r["from_cache"] and t.get("total") is not None:
                latencies.append(t["total"])
                gen.append(t.get("generation", 0))
                fresh_done += 1
        done = len(rows) - counts.get("pending", 0)
        active = job["active_seconds"] or 0.0
        segment_start = self._run_started.get(job_id)
        if segment_start is not None:  # include the segment that is running right now
            active += time.time() - segment_start
        throughput = (fresh_done / active) if active > 0 and fresh_done else None
        remaining = counts.get("pending", 0)
        status = {
            **job,
            "done": done,
            "counts": counts,
            "wall_seconds": round(active, 1),
            "throughput_qps": round(throughput, 3) if throughput else None,
            "latency_p50_ms": round(_percentile(latencies, 50) or 0) if latencies else None,
            "latency_p95_ms": round(_percentile(latencies, 95) or 0) if latencies else None,
            "generation_median_ms": round(statistics.median(gen)) if gen else None,
            "eta_seconds": round(remaining / throughput) if throughput and remaining else None,
            "unique_questions": len({r["qkey"] for r in rows if r["question"]}),
        }
        if include_rows:
            status["rows"] = [{"idx": r["idx"], "question": r["question"], "status": r["status"],
                               "from_cache": bool(r["from_cache"]), "result": r["result"]} for r in rows]
        return status

    def export(self, job_id: str, fmt: str) -> tuple[bytes, str]:
        status = self.job_status(job_id)
        rows = self.store.job_rows(job_id)
        records = export_rows(status, rows)
        doc = self.store.get_document(status["doc_id"]) or {}
        if fmt == "csv":
            return to_csv(records), "text/csv"
        summary = {
            "document": doc.get("name"), "document_sha256_prefix": status["doc_id"],
            "questions_file": status["questions_name"], "provider": status["provider"],
            "model": status["model"], "prompt_version": PROMPT_VERSION, "status": status["status"],
            "rows": len(rows), "unique_questions": status["unique_questions"], "counts": status["counts"],
            "wall_seconds": status["wall_seconds"], "throughput_questions_per_second": status["throughput_qps"],
            "latency_p50_ms": status["latency_p50_ms"], "latency_p95_ms": status["latency_p95_ms"],
            "concurrency": status["concurrency"],
        }
        return to_xlsx(records, summary), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
