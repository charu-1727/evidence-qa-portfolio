# Security

## Local-only design

Evidence QA is built to run on your own machine, not to be exposed to the internet.
Every protection in this codebase assumes that assumption holds.

**Default binding** — The server binds to `127.0.0.1:8000` (loopback only).
Passing `HOST=0.0.0.0` is overridden with a warning; the app refuses to bind to
non-loopback addresses.

**Trusted hosts** — The FastAPI app enforces an allowlist of `localhost` and
`127.0.0.1` via Starlette's `TrustedHostMiddleware`. Requests arriving with any
other `Host` header return HTTP 400. The allowlist is configurable via the
`ALLOWED_HOSTS` environment variable (comma-separated) if you need to add an
additional loopback alias.

**CSRF protection** — Browser requests that include an `Origin` header are
accepted only when that origin matches `http://localhost:{PORT}` or
`http://127.0.0.1:{PORT}`. Requests without an `Origin` header (curl, the
Python SDK, CLI tools) are not restricted. This protects local sessions from
drive-by cross-site requests while keeping the developer workflow frictionless.

**Upload limits** — Document uploads are capped at 50 MB compressed. For DOCX
and XLSX files (ZIP-based formats) the sum of uncompressed entry sizes is also
checked against a 500 MB limit to prevent zip-bomb attacks.

**Input validation** — Malformed `bbox` query parameters and negative `offset`
values are rejected with HTTP 400. Unexpected server-side exceptions return a
generic 422 message; full details are written to the server log only.

## What this does NOT protect against

* Multi-user or network-exposed deployments — do not add a reverse proxy and
  expose this app to the internet without a proper auth layer.
* Malicious documents — the PDF/DOCX/XLSX parsers process untrusted bytes; a
  crafted file could trigger a parser bug. Keep dependencies up to date.
* Secrets in uploaded documents — files are stored on disk in `DATA_DIR`
  (default: `./data`); ensure that directory has appropriate filesystem
  permissions.

## Reporting issues

Open an issue in the repository. For sensitive findings, use GitHub's private
vulnerability reporting feature.
