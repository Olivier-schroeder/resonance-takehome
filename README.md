# claimcheck: pre-submission claim check (Resonance take-home)

> Problem statement, approach and results: written as the build completes.
> Framing so far: [`docs/framing.md`](docs/framing.md).

## Quick start

Requires [uv](https://docs.astral.sh/uv/). uv installs the right Python (3.13) itself.

```bash
uv sync                      # create .venv and install dependencies
uv run claimcheck app        # the demo app in your browser (no API key needed)
uv run claimcheck quality    # clean + validate the data, write reports/data_quality.md
uv run claimcheck predict    # check every claim, write predictions.csv + reasons and fixes
uv run claimcheck evaluate   # walk-forward accuracy on the history: reports/evaluation.md
```

## The demo app

`uv run claimcheck app` opens four screens, one per user:

| Screen | For | Shows |
|---|---|---|
| Claims to check | Billing specialist | Predicted denials and dollars at risk; click a claim for every broken rule with its reason, fix and source |
| Rule updates | Rules owner | Draft a change from a payer document (LLM), the code checks and impact, and approve it by name |
| How well it works | Manager / reviewer | The walk-forward evaluation and the LLM evaluation |
| Data quality | Analyst | What cleaning changed and what was found |

The demo approval edits `config/demo/` and `proposals/`; restore them afterwards with
`git checkout -- config/demo proposals`.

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

## Keeping the rules up to date: the LLM step

The only LLM call in the project is in [`drafting.py`](src/claimcheck/drafting.py): when a payer
issues a bulletin, the LLM (Claude Opus 5.5) drafts the change to that payer's settings in
`config/rules.yaml`. It writes *settings within a fixed schema*, never code, and never decides a
claim. Plain code ([`review.py`](src/claimcheck/review.py)) then checks the proposal: every quoted
sentence must appear in the document, locked settings (the learned priority order) must not change,
no two rules may apply on the same date, and the engine replays the history to show the effect on
real claims. A person approves before anything changes.

```bash
# The rules as they stood before Harbor's weekend-U3 notice; the notice arrives:
uv run claimcheck draft-rule data/raw/payers/PY02_harbor_bulletin_2026-08.md --payer PY02 \
  --rules config/demo/rules_before_harbor_notice.yaml
uv run claimcheck approve proposals/<proposal>.yaml --by "<name>"   # a person decides
uv run claimcheck eval-drafting   # four documents with a known right answer
```

LLM answers are saved in `proposals/llm_cache/` (keyed by model, prompt, document and rules), so
these commands run offline and free after the first call. `--refresh` asks again. Tests that call
the real API run only with `CLAIMCHECK_LIVE=1`.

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
| Draft (LLM) | `drafting.py` | The only LLM call: payer document -> proposed payer rules, quotes, open questions; cached |
| Review | `review.py` | Plain-code checks (quotes, locked settings, no overlap), diff, impact replay, human approval |
| Evaluate the LLM | `drafting_eval.py` | Four documents with a known right answer, compared by behaviour |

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
