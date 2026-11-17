# Security policy

CargoSentinel is a hackathon prototype and is not deployed anywhere. It still handles API tokens, so a few rules apply.

## Reporting a problem

If you find a vulnerability or a leaked secret in this repo, please don't open a public issue. Use GitHub's private reporting instead: **Security → Report a vulnerability**. You can also email the maintainer directly.

## Secrets

- Telstra and Anthropic tokens go in `.env`, which is git-ignored. Never in code, tests or issues.
- Telstra sandbox tokens are short-lived. Generate a fresh one for each session.
- Every push is scanned by gitleaks, locally (pre-commit hook) and in CI.
- If a secret does get pushed, revoke it first, then clean the history. Deleting the file is not enough.

## Data

The simulator uses made-up phone numbers (`+614000000xx`) and public highway coordinates. No real customer, device or location data should ever be committed.
