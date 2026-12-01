# Resonance take-home

> Problem statement, approach and results: to be written once the scope is agreed.

## Quick start

Requires [uv](https://docs.astral.sh/uv/). uv installs the right Python (3.13) itself.

```bash
uv sync                      # create .venv and install dependencies
uv run pytest -m "not live"  # tests (no API calls)
uv run ruff check            # lint
uv run ruff format           # format
uv run mypy                  # type check
uv run pre-commit install    # once: run all checks before every commit
```

The Anthropic API key is read from the `ANTHROPIC_API_KEY` environment variable only.
It never goes in code, git or logs (see `.env.example`).

## Layout

```
src/resonance_case/   application code
tests/                pytest tests (tests marked `live` call the real API and are opt-in)
docs/                 design sketch and notes
data/raw/             synthetic case data pack, as received (read-only)
case/                 original case pack (not committed)
DECISIONS.md          log of decisions, trade-offs and corrections while building with AI
```
