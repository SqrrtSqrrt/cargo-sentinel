.PHONY: help setup demo run sim attacks honest dashboard test lint format check docker-up docker-down clean

PY ?= python3
VENV := .venv
BIN := $(VENV)/bin

help:  ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

setup:  ## Create the venv, install everything, install git hooks
	$(PY) -m venv $(VENV)
	$(BIN)/pip install -U pip
	$(BIN)/pip install -r requirements-dev.txt
	$(BIN)/pre-commit install
	@test -f .env || cp .env.example .env
	@echo "Ready. Activate with: source $(VENV)/bin/activate"

demo:  ## The live demo in one command: API, dashboard, browser, trucks on Enter
	$(PY) scripts/demo.py

run:  ## Start the API on http://localhost:8000
	cd backend && ../$(BIN)/uvicorn app.main:app --reload --port 8000

sim:  ## Run the truck simulator against the local API
	$(BIN)/python simulator/simulate.py

attacks:  ## Run every attack scenario against the local API and print the report
	$(BIN)/python simulator/simulate.py --set attacks --interval 0 --report

honest:  ## Run the noisy honest fleet (false-alarm check) and print the report
	$(BIN)/python simulator/simulate.py --set honest --interval 0 --report

dashboard:  ## Serve the dashboard on http://localhost:8080
	$(BIN)/python -m http.server 8080 --directory dashboard

test:  ## Run the test suite with coverage
	$(BIN)/pytest --cov --cov-report=term-missing

lint:  ## Lint and check formatting (what CI runs)
	$(BIN)/ruff check .
	$(BIN)/ruff format --check .

format:  ## Auto-fix lint issues and format the code
	$(BIN)/ruff check --fix .
	$(BIN)/ruff format .

check: lint test  ## Everything CI checks, run locally before pushing

docker-up:  ## Run API + dashboard in Docker
	docker compose up --build

docker-down:  ## Stop the Docker stack
	docker compose down

clean:  ## Remove caches
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	rm -rf .pytest_cache .ruff_cache .coverage htmlcov
