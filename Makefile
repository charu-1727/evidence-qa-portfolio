# One-command workflows. Python 3.10+ required.
PY ?= python3
VENV = .venv
BIN = $(VENV)/bin

.PHONY: setup run test eval-retrieval eval eval-all fixtures clean

setup:            ## create venv, install, create .env
	test -d $(VENV) || $(PY) -m venv $(VENV)
	$(BIN)/pip install -q --upgrade pip
	$(BIN)/pip install -q -e ".[dev]"
	test -f .env || cp .env.example .env
	@echo "\nSetup done. Start Ollama and run: make run\n"

run: setup        ## start the app on http://127.0.0.1:8000
	$(BIN)/python -m evidence_qa

test:             ## unit + integration tests (no model needed)
	$(BIN)/python -m pytest -q

fixtures:         ## regenerate adversarial eval fixtures
	$(BIN)/python scripts/make_fixtures.py
	$(BIN)/python scripts/make_soa_workload.py

eval-retrieval:   ## retrieval recall@k on every golden set (seconds, no model)
	$(BIN)/python scripts/run_eval.py --retrieval-only

eval:             ## end-to-end eval with the configured provider (PROVIDER / MODEL overridable)
	$(BIN)/python scripts/run_eval.py --provider $(or $(PROVIDER),ollama) $(if $(MODEL),--model $(MODEL),)

eval-all:         ## local model + extractive floor + every configured hosted model, then the table
	$(BIN)/python scripts/run_eval.py --provider extractive
	$(BIN)/python scripts/run_eval.py --provider ollama
	-$(BIN)/python scripts/run_eval.py --provider openai --skip-unconfigured
	-$(BIN)/python scripts/run_eval.py --provider anthropic --skip-unconfigured
	$(BIN)/python scripts/compare_runs.py

clean:
	rm -rf data .pytest_cache
