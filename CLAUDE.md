# CLAUDE.md: how we work on this project

Pre-submission claim check for Exchange4Health (Resonance graduate take-home).
Framing: `docs/framing.md`. Decisions and corrections: `DECISIONS.md`.

## Working agreement (Olivier ↔ Claude Code)
- **Plan before code.** Propose scope and design, wait for approval, then build in small steps.
- **Explain as you go.** Key design decisions and trade-offs, so every choice can be defended.
- **Plain code first.** Deterministic code wherever rules are clear; the LLM only where it adds
  real value. Say which is which.
- **Testing from the start.** Every step ships with tests; we must be able to report how well
  it works.
- **Log in `DECISIONS.md`.** What we decided, why, what the AI got wrong and how we caught it.
- **Challenge.** Push back when a framing or request is weak.
- **Olivier understands every line we ship.** Keep code short and readable over clever.

## Constraints
- 2–4 hours of Olivier's time; due Thu 3 Dec 2026, 6pm UK; demo on Fri 4 Dec on his laptop.
- `ANTHROPIC_API_KEY` only from the environment. Never in code, README, git or logs.
  $40 credit: no LLM per claim; few, cached calls; cheapest adequate model.
- The demo must run offline and reliably (cached LLM outputs).

## Git workflow (Fundamentals of Data Science, lecture 2)
- One branch per step (`step/<name>`), small commits, push, open a PR, Olivier reviews, merge
  into `main`. Never commit directly to `main`.
- Pre-commit hooks (ruff, mypy, hygiene) run before each commit; GitHub Actions re-runs the
  checks on every push.

## Data-wrangling conventions (same lecture; mapping in `docs/lecture_practices.md`)
- polars, not pandas. Read raw CSVs as strings; parse every type explicitly.
- `data/raw` is immutable. Cleaning returns new frames and records every change it makes.
- Tidy data: define the observation level of every table (one claim, one visit, one
  authorization) and aggregate to the claim's level (patient × service × date) before joining.
- Keep the client's column names. Any mapping (e.g. payer names) is a dict constant in CAPITALS
  at the top of the module; user-facing settings live in config (`rules.yaml`).
- Dates: parse with explicit formats only, never inferred.
- Missing values: harmonise to null; never impute claim fields. A missing `auth_id` is the
  signal for D07, not a gap to fill.
- Joins: state the expected row count before every join and assert it after; count unmatched
  keys (anti-join).
- No leakage: `status`, `paid_amount`, `denial_code` and `remark` exist only after adjudication.
  They are labels, never inputs. Document-only rules are scored on the full history; anything
  learned from outcomes is validated walk-forward (expanding window by month of date of
  service), never with random folds. `claims_to_check` is never used for tuning.
- Develop and test on small toy data frames that cover the edge cases.

## Commands
`uv sync` · `uv run pytest -m "not live"` · `uv run ruff check` · `uv run ruff format` ·
`uv run mypy` · `uv run pre-commit run --all-files`
