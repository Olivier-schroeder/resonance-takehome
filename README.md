# claimcheck: pre-submission claim check (Resonance take-home)

> Problem statement, approach and results: written as the build completes.
> Framing so far: [`docs/framing.md`](docs/framing.md).

## Quick start

Requires [uv](https://docs.astral.sh/uv/). uv installs the right Python (3.13) itself.

```bash
uv sync                      # create .venv and install dependencies
uv run claimcheck quality    # clean + validate the data, write reports/data_quality.md
uv run claimcheck predict    # check every claim, write predictions.csv + reasons and fixes
uv run claimcheck evaluate   # walk-forward accuracy on the history: reports/evaluation.md
```

## How well it works

Walk-forward on the history (test on each month July-October, learning only from earlier
months; [`reports/evaluation.md`](reports/evaluation.md)):

| | Paid/denied | Exact denial code |
|---|---|---|
| Baseline: predict "paid" for everything | 71.0% | - |
| Payer documents only | 97.4% | 94.9% |
| + Summit rule inferred from denials | 98.1% | 95.4% |
| + payer priority order learned from history | **98.1%** (CI 97.6-98.6%) | **97.4%** (CI 96.8-97.9%) |

In the test months, $86k of $92k denied is caught before submission ($69k of it fixable by the
biller); 1 paid claim ($38) is wrongly flagged. Most misses are the ~2% of denials the payer
gives no reason for. The data is synthetic and rule-generated: live accuracy must be monitored.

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
| Rules | `config/rules.yaml`, `rules.py` | Each payer's rules with a cited source; a strict schema rejects malformed rules |
| Stream | `prepare.py` | Both claim files as one timeline in submission order, with verified visit minutes and authorization attached (checked joins) |
| Check | `checks.py` | One plain function per denial code: reason, fix, source |
| Engine | `engine.py` | Runs every check, predicts the payer's top-priority code, keeps running totals (duplicates, authorization units, daily maximum) |
| Priority | `precedence.py` | Learns each payer's reporting order from past denials (head-to-head counts) |
| Evaluate | `evaluate.py` | Walk-forward by month, ablation (V1-V3), bootstrap CIs, per-code precision/recall, errors in dollars |

Outputs: [`predictions.csv`](predictions.csv) (`claim_id,status,denial_code`) and
[`reports/verdicts_to_check.csv`](reports/verdicts_to_check.csv) (all failed rules, reasons,
fixes, sources, review flags).

**Assumptions:** slashed dates are US (MM/DD/YYYY); a visit belongs to its clock-in date;
same-day submissions are ordered by claim ID; an earlier past claim's outcome is known when a
later claim is checked; claims to check use up authorization units if predicted paid; Summit's
"whole hours" rule (from 1 Jul 2026) is inferred from denial remarks, not a document.

## Layout

```
src/claimcheck/       application code
tests/                pytest tests (toy frames + a regression test on the real data)
config/rules.yaml     payer rules with sources (the only place rules live)
reports/              generated reports (committed so reviewers can read them)
predictions.csv       predicted outcome for each claim to check
docs/                 framing, design sketch, lecture practices
data/raw/             synthetic case data pack, as received (read-only)
case/                 original case brief (not committed)
DECISIONS.md          decisions, trade-offs and corrections while building with AI
CLAUDE.md             working agreement and conventions for Claude Code
```
