"""SQLite persistence: documents, answer cache, batch jobs and their rows.

Why persist: a 150-question batch on a laptop model takes minutes. A browser
refresh, a closed tab or a server restart must not throw that work away. Every
completed row is written as soon as it finishes; an interrupted job resumes
from the rows that are still missing.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY, name TEXT, file_type TEXT, size INTEGER, path TEXT,
    report TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS answer_cache (
    doc_id TEXT, provider TEXT, model TEXT, prompt_version TEXT, qkey TEXT, result TEXT,
    created_at REAL, PRIMARY KEY (doc_id, provider, model, prompt_version, qkey)
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, doc_id TEXT, provider TEXT, model TEXT, status TEXT,
    questions_name TEXT, total INTEGER, concurrency INTEGER, created_at REAL,
    started_at REAL, finished_at REAL, active_seconds REAL DEFAULT 0, error TEXT
);
CREATE TABLE IF NOT EXISTS job_rows (
    job_id TEXT, idx INTEGER, question TEXT, qkey TEXT, source TEXT, status TEXT,
    result TEXT, from_cache INTEGER DEFAULT 0, completed_at REAL,
    PRIMARY KEY (job_id, idx)
);
"""


class Store:
    def __init__(self, data_dir: str | Path):
        self.dir = Path(data_dir)
        (self.dir / "documents").mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.dir / "evidence_qa.sqlite3", check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)
        self._db.commit()

    def _exec(self, sql: str, args=()):
        with self._lock:
            cur = self._db.execute(sql, args)
            self._db.commit()
            return cur

    def _all(self, sql: str, args=()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    # ---- documents ------------------------------------------------------------
    def save_document(self, doc_id: str, name: str, file_type: str, data: bytes, report: dict) -> dict:
        path = self.dir / "documents" / f"{doc_id}.{file_type}"
        if not path.exists():
            path.write_bytes(data)
        self._exec(
            "INSERT OR REPLACE INTO documents VALUES (?,?,?,?,?,?,?)",
            (doc_id, name, file_type, len(data), str(path), json.dumps(report), time.time()),
        )
        return self.get_document(doc_id)

    def get_document(self, doc_id: str) -> dict | None:
        rows = self._all("SELECT * FROM documents WHERE id=?", (doc_id,))
        if not rows:
            return None
        row = rows[0]
        row["report"] = json.loads(row["report"] or "{}")
        return row

    def list_documents(self) -> list[dict]:
        return self._all("SELECT id, name, file_type, size, created_at FROM documents ORDER BY created_at DESC")

    # ---- answer cache -----------------------------------------------------------
    def cached_answer(self, doc_id, provider, model, prompt_version, qkey) -> dict | None:
        rows = self._all(
            "SELECT result FROM answer_cache WHERE doc_id=? AND provider=? AND model=? AND prompt_version=? AND qkey=?",
            (doc_id, provider, model, prompt_version, qkey),
        )
        return json.loads(rows[0]["result"]) if rows else None

    def cache_answer(self, doc_id, provider, model, prompt_version, qkey, result: dict):
        if result.get("status") == "error":
            return  # never cache failures
        self._exec("INSERT OR REPLACE INTO answer_cache VALUES (?,?,?,?,?,?,?)",
                   (doc_id, provider, model, prompt_version, qkey, json.dumps(result), time.time()))

    # ---- jobs -------------------------------------------------------------------
    def create_job(self, doc_id, provider, model, questions_name, rows: list[dict], concurrency: int) -> str:
        job_id = uuid.uuid4().hex[:12]
        with self._lock:
            self._db.execute("INSERT INTO jobs (id, doc_id, provider, model, status, questions_name, total, "
                             "concurrency, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                             (job_id, doc_id, provider, model, "queued", questions_name, len(rows),
                              concurrency, time.time()))
            self._db.executemany(
                "INSERT INTO job_rows (job_id, idx, question, qkey, source, status) VALUES (?,?,?,?,?,?)",
                [(job_id, r["idx"], r["question"], r["qkey"], json.dumps(r["source"]), "pending") for r in rows],
            )
            self._db.commit()
        return job_id

    def get_job(self, job_id: str) -> dict | None:
        rows = self._all("SELECT * FROM jobs WHERE id=?", (job_id,))
        return rows[0] if rows else None

    def list_jobs(self, doc_id: str | None = None) -> list[dict]:
        if doc_id:
            return self._all("SELECT * FROM jobs WHERE doc_id=? ORDER BY created_at DESC", (doc_id,))
        return self._all("SELECT * FROM jobs ORDER BY created_at DESC")

    def update_job(self, job_id: str, **fields):
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        self._exec(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id))

    def add_active_seconds(self, job_id: str, seconds: float):
        self._exec("UPDATE jobs SET active_seconds = COALESCE(active_seconds,0) + ? WHERE id=?", (seconds, job_id))

    def pending_rows(self, job_id: str) -> list[dict]:
        return self._all("SELECT idx, question, qkey FROM job_rows WHERE job_id=? AND status='pending' ORDER BY idx",
                         (job_id,))

    def complete_row(self, job_id: str, idx: int, result: dict, from_cache: bool):
        self._exec("UPDATE job_rows SET status=?, result=?, from_cache=?, completed_at=? WHERE job_id=? AND idx=?",
                   (result.get("status", "error"), json.dumps(result), int(from_cache), time.time(), job_id, idx))

    def job_rows(self, job_id: str) -> list[dict]:
        rows = self._all("SELECT * FROM job_rows WHERE job_id=? ORDER BY idx", (job_id,))
        for r in rows:
            r["source"] = json.loads(r["source"] or "{}")
            r["result"] = json.loads(r["result"]) if r["result"] else None
        return rows

    def status_counts(self, job_id: str) -> dict:
        rows = self._all("SELECT status, COUNT(*) AS n FROM job_rows WHERE job_id=? GROUP BY status", (job_id,))
        return {r["status"]: r["n"] for r in rows}

    def unfinished_jobs(self) -> list[dict]:
        return self._all("SELECT * FROM jobs WHERE status IN ('queued','running')")
