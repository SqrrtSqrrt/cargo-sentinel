# CLAUDE.md

Guidance for AI agents (Claude Code, the GitHub review bot) working in this repo.
Humans should read CONTRIBUTING.md, which says the same things at more length.

## What this is

CargoSentinel, a Telstra IoT Fest 2026 hackathon entry. It flags GPS spoofing and
tracker jamming on trucks by checking tracker reports against the Telstra network's
own view of the device. Deadline: 30 Nov 2026.

## Layout

- `backend/app/rules.py`: the detection engine (integrity, evidence, score, silences). This is the core of the project. Thresholds are at the top; `docs/threat-model.md` explains them.
- `backend/app/telstra_client.py`: every call to a Telstra API (and to Cisco Control Center) goes through here. Nothing else talks to Telstra. `scripts/sandbox_check.py` uses it to check the real APIs.
- `backend/app/agent.py`: risk score and plain-English explanation per alert.
- `backend/app/investigator.py`: the agentic step. Claude Haiku 5.5 (or the offline playbook) investigates medium/high alerts with allow-listed tools; guardrails are in code. Tests use a fake client, never the real API.
- `backend/app/dispatch.py`: the Action step. Playbook per alert type, webhook notifications, escalation when nobody acknowledges.
- `backend/app/config.py`: all settings come from env vars via this module. Do not call `os.getenv` elsewhere.
- `simulator/simulate.py`: demo fleet (TRK-001 to TRK-004), `ATTACK_TRUCKS` with their expected outcomes, and a noisy honest fleet. `tests/test_attacks.py` runs them.
- `dashboard/index.html`: static page, no build step, no framework.
- `contracts/*.schema.json`: the JSON shapes shared by simulator, backend and dashboard.

## Rules

- Never commit secrets. Tokens live in `.env`, which is git-ignored. Only `.env.example` (empty values) is tracked.
- If you change the shape of a position report or an alert, update the matching schema in `contracts/` in the same PR. `tests/test_contracts.py` enforces this.
- The four demo scenarios in `tests/test_api.py` are the demo script. Don't change their expected outcome without saying so in the PR.
- Tests run in mock mode only. Never make real network calls from tests.
- Every outgoing HTTP call needs a timeout.
- Keep the dashboard dependency-free apart from Leaflet.

## Commands

```bash
make setup    # venv, deps, git hooks
make check    # lint + tests, same as CI
make run      # API on :8000
make sim      # run the simulator
```

## Style

Python 3.11+, ruff for lint and format (line length 100). Type hints on public functions.
Commit messages follow Conventional Commits (`feat:`, `fix:`, `chore:`, `docs:`, `test:`).
