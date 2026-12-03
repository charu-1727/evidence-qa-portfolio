#!/usr/bin/env bash
# One command from a clean clone:  ./run.sh
set -euo pipefail
cd "$(dirname "$0")"
make setup
if ! curl -s --max-time 2 http://localhost:11434/api/tags >/dev/null; then
  echo "Ollama is not reachable on localhost:11434. Start the Ollama app (or 'ollama serve'),"
  echo "then 'ollama pull qwen3:4b'. You can still use the Extractive baseline or a hosted provider."
fi
exec .venv/bin/python -m evidence_qa
