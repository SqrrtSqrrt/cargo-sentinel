# Contributing

## First-time setup

```bash
git clone https://github.com/SqrrtSqrrt/cargo-sentinel.git
cd cargo-sentinel
make setup                 # creates .venv, installs deps, installs git hooks, creates .env
source .venv/bin/activate
make check                 # should pass straight away
```

On Windows without `make`, run the commands from the Makefile by hand, or use WSL.

## Environments

The backend reads its settings from environment variables, loaded from `.env` if it exists. See `.env.example` for the full list.

| `APP_ENV` | Telstra APIs | Used for |
|---|---|---|
| `development` (default) | mocked, offline | day-to-day work, tests, CI |
| `sandbox` | real TDev sandbox | checking the integration, needs Telstra tokens or credentials (see `.env.example`) |
| `demo` | either | the build used for the video and the finale |

The app refuses to start in sandbox mode without a token, so a missing secret fails loudly instead of silently falling back to mocks.

## Workflow

1. Never push straight to `main`. The pre-commit hook blocks commits on `main` locally.
2. Create a branch from `main`: `feat/short-name`, `fix/short-name`, `chore/short-name` or `docs/short-name`.
3. Commit with [Conventional Commits](https://www.conventionalcommits.org): `feat: add trail lines on the map`.
4. Run `make check` before pushing.
5. Open a pull request and fill in the template.
6. Wait for CI to go green and for the review (human or Claude). Then squash and merge.

## What runs on every pull request

| Check | What it does |
|---|---|
| **CI / Lint** | `ruff check` and `ruff format --check` |
| **CI / Tests** | pytest on Python 3.11 and 3.12, coverage must stay above 75% |
| **CI / Docker** | builds the API image and checks that it answers on `/` |
| **Security / gitleaks** | scans the full git history for leaked secrets |
| **Security / pip-audit** | checks dependencies against known vulnerabilities |
| **Security / CodeQL** | static security analysis of the Python and JavaScript |
| **Claude code review** | AI review with inline comments, guided by `CLAUDE.md` |

You can also mention `@claude` in any PR or issue comment to ask a question or request a change.

## Tests

- `tests/test_rules.py`: one test per detection rule.
- `tests/test_api.py`: runs the full 60-tick demo through the API and checks the outcome of each truck.
- `tests/test_contracts.py`: checks that simulator output and API alerts match `contracts/`.

New detection logic needs a test in `test_rules.py`. A new scenario in the simulator needs its expected outcome in `test_api.py`.
