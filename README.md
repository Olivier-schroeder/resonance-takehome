# claimcheck: pre-submission claim check (Resonance take-home)

> Problem statement, approach and results: written as the build completes.
> Framing so far: [`docs/framing.md`](docs/framing.md).

## Quick start

Requires [uv](https://docs.astral.sh/uv/). uv installs the right Python (3.13) itself.

```bash
uv sync                      # create .venv and install dependencies
uv run claimcheck quality    # clean + validate the data, write reports/data_quality.md
```

Development:

```bash
uv run pytest -m "not live"  # tests (no API calls)
uv run ruff check            # lint
uv run ruff format           # format
uv run mypy                  # type check
uv run pre-commit install    # once: run all checks before every commit
```

The Anthropic API key is read from the `ANTHROPIC_API_KEY` environment variable only.
It never goes in code, git or logs (see `.env.example`).

## Pipeline so far

| Step | Module | What it does |
|---|---|---|
| Ingest | `ingest.py` | Reads every CSV as text: no type is guessed |
| Clean | `clean.py` | Payer names → IDs, ISO and US dates parsed explicitly, codes trimmed / upper-cased, exact duplicate rows dropped; every change counted; unfixable rows quarantined with a reason |
| Validate | `quality.py` | Checks on the cleaned data, each with a severity and a decision; report in [`reports/data_quality.md`](reports/data_quality.md); exits non-zero on any error |

## Layout

```
src/claimcheck/       application code
tests/                pytest tests (toy frames + a regression test on the real data)
reports/              generated reports (committed so reviewers can read them)
docs/                 framing, design sketch, lecture practices
data/raw/             synthetic case data pack, as received (read-only)
case/                 original case brief (not committed)
DECISIONS.md          decisions, trade-offs and corrections while building with AI
CLAUDE.md             working agreement and conventions for Claude Code
```
