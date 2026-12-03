"""`python -m evidence_qa` starts the web app on http://127.0.0.1:8000"""

import os
import sys

import uvicorn

_LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def main() -> None:
    host = os.getenv("HOST", "127.0.0.1")
    if host not in _LOOPBACK:
        print(
            f"WARNING: HOST={host!r} is not a loopback address. "
            "This app is designed for local use only. Binding to 127.0.0.1 instead.",
            file=sys.stderr,
        )
        host = "127.0.0.1"
    port = int(os.getenv("PORT", "8000"))
    print(f"\n  Evidence QA running at http://{host}:{port}\n")
    uvicorn.run("evidence_qa.api:app", host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
