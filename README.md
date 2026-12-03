# claimcheck: catching claim denials before submission

Resonance graduate take-home: Exchange4Health case, synthetic data.

**In one paragraph.** In the claims history, **29% of claims are denied**, and almost every
denial breaks a rule that was knowable *before* submission: missing visit verification, late
filing, an authorization problem, a wrong modifier, units that verified time does not support.
`claimcheck` checks each claim against its payer's rules before it is sent: it predicts paid or
denied and the code the payer will report, explains every problem, cites the payer document
the rule comes from, and suggests the fix. The rules are checked by **plain code**: exact,
auditable, free to run, and offline. The **LLM** does the one job that needs reading
comprehension: when a payer issues a new bulletin, it **drafts the rule change**, which code
checks and **a person approves**. Tested walk-forward on the history, it gets **98.1% of
paid/denied and 97.4% of exact denial codes right**, against 71% for "assume everything is paid".

The design in three parts: the whole option space, what is built, and where it goes next.
Throughout, colour shows who does the work (code, LLM, person) and **dashed boxes are not
built**.

**1. Overview:** four things a denial-prevention system can do along a claim's life. This
submission builds B (check) and D (maintain).

![Design 1: overview](docs/design_1_overview.svg)

**2. What is built:** B and D in detail, with the next steps that belong inside them.

![Design 2: what is built](docs/design_2_built.svg)

**3. Where it goes:** A (prevent, before the visit) and C (learn from what payers answer), on
the same principle.

![Design 3: where it goes](docs/design_3_next.svg)

## The problem and the scope

- **User:** the billing specialist at a home care agency, just before submitting a batch;
  second user: whoever maintains each payer's rules.
- **Job:** for each claim, will it be paid? If not, which code, why, and how to fix it?
- **In scope:** the pre-submission check, keeping payer rules current, and evidence that both
  work. **Out of scope:** appeals after a denial, payer-side fraud analytics, payment posting,
  and editing or submitting claims automatically (the tool advises; a person submits).
- Full framing: [`docs/framing.md`](docs/framing.md).

## Quick start

Requires [uv](https://docs.astral.sh/uv/) (it installs Python 3.13 and the exact library
versions itself). No API key is needed to run anything below: the LLM's answers are saved.
To install uv: `curl -LsSf https://astral.sh/uv/install.sh | sh` on macOS and Linux, or
`powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"` on Windows.
Everything below is tested automatically on Linux, macOS and Windows on every change.
On Windows, clone into a short folder such as `C:\dev\`: one file in the Anthropic library has
a very long name, and a deep folder pushes its path past Windows' 260-character limit (imports
then fail).

```bash
uv sync                      # install
uv run claimcheck app        # the demo app in your browser
uv run claimcheck predict    # predictions.csv + reasons and fixes for the 546 claims to check
uv run claimcheck evaluate   # walk-forward accuracy on the history -> reports/evaluation.md
uv run claimcheck quality    # clean + validate the data -> reports/data_quality.md
uv run claimcheck eval-drafting   # the LLM step on four documents with a known answer
```

Outputs for review without running anything: [`predictions.csv`](predictions.csv)
(`claim_id,status,denial_code`), [`reports/verdicts_to_check.csv`](reports/verdicts_to_check.csv)
(every broken rule with reason, fix and source), [`reports/evaluation.md`](reports/evaluation.md),
[`reports/rule_drafting_eval.md`](reports/rule_drafting_eval.md),
[`reports/data_quality.md`](reports/data_quality.md).

## What it does

### 1. Clean and validate the data (plain code)
Every file is read as text and parsed explicitly; each cleaning rule counts what it changed;
a row that cannot be cleaned is quarantined with a reason, never guessed. Findings include
9 spellings of 3 payers, two date formats, codes with stray spaces, 32 duplicated export rows
(dropped) versus 30 genuine duplicate *claims* (kept: they are the D05 signal), and 12 denials
whose remark contradicts their code (label noise). Report: [`reports/data_quality.md`](reports/data_quality.md).

### 2. Check every claim (plain code)
- One timeline of both claim files in submission order, each claim joined to its verified
  visit minutes and its authorization (every join's row count is checked).
- One small function per denial code (D01-D10), each returning the reason, the fix and the
  rule's source. Running totals handle duplicates, authorization units used and Harbor's daily
  maximum. All broken rules are reported; the predicted code is the payer's top-priority one.
- Each payer's rules live in [`config/rules.yaml`](config/rules.yaml), every setting with its
  source, validated by a strict schema. One rule is in no document: Summit denies claims not
  billed in whole hours from 1 July 2026. It was found from denial remarks, is marked
  `documented: false`, and every claim relying on it is flagged for human review.
- Which code a payer reports when several rules break is learned by counting past denials
  (Summit reports authorization problems first; Northwind and Harbor the units problem).

### 3. Keep the rules current (the only LLM step)
[`drafting.py`](src/claimcheck/drafting.py) is the only file that calls an LLM (Claude Opus
5.5). Given a payer document and the payer's current rules, it returns the rules as they must
be afterwards, **in the engine's own schema**, with exact quotes and open questions. It writes
*settings, not code*, sees no patient data and decides nothing. Then plain code
([`review.py`](src/claimcheck/review.py)) checks that every quote appears in the document,
that locked settings (the learned priority order) are untouched and that no two rules apply on
the same date, and replays the history to show the effect on real claims. A person approves by
name; only then does the rules file change. Answers are cached, so the demo runs offline.

### 4. The demo app
`uv run claimcheck app` opens four screens, one per user: **Claims to check** (biller:
predicted denials by money at risk; click a claim for reasons, fixes and sources), **Rule
updates** (rules owner: Harbor's weekend-modifier notice arrives, the LLM drafts, the checks and
impact are shown, you approve), **How well it works** and **Data quality**. The demo approval
edits `config/demo/` and `proposals/`; reset with `git checkout -- config/demo proposals`.

## Where AI is used, and where it is not

| Part | Plain code or AI | Why |
|---|---|---|
| Cleaning, validation | Plain code | Rules are clear; every change must be countable |
| Checking each claim | Plain code | Payer rules are crisp (dates, units, codes): exact, auditable, free, offline |
| Payer priority order | Counting (statistics) | Labelled history answers it exactly; reviewed by a person |
| Drafting rule changes from documents | **LLM**, checked by code, approved by a person | Reading prose into precise settings is the real bottleneck: 180+ payers keep issuing bulletins |
| Approving any rule change | **Person** | Accountability for a wrong rule cannot sit with an algorithm |

## How well it works

Walk-forward on the history: test on each month July-October, learning only from claims
whose outcome was known before that month (details: [`reports/evaluation.md`](reports/evaluation.md)).

| | Paid/denied | Exact denial code |
|---|---|---|
| Baseline: predict "paid" for everything | 71.0% | - |
| Payer documents only | 97.4% | 94.9% |
| + Summit rule inferred from denials | 98.1% | 95.4% |
| + payer priority order learned from history | **98.1%** (95% CI 97.6-98.6%) | **97.4%** (95% CI 96.8-97.9%) |

- **In dollars (test months):** $86k of the $92k denied is flagged before submission, $69k of
  it fixable by the biller; 1 paid claim ($38) is wrongly flagged.
- **Misses:** mostly the ~2% of denials the payer gives no reason for ("contact payer"),
  which look random in the data; and July's whole-hours denials, before that rule was known:
  drift, shown on purpose, which is why the rule-update step and monitoring matter.
- **The LLM step:** 4 of 4 documents drafted right (the two real bulletins, a Summit amendment
  and a no-change notice), compared by behaviour on every service and date; about $0.13 in
  total ([`reports/rule_drafting_eval.md`](reports/rule_drafting_eval.md)).
- **Tests:** 118 automated tests (each rule on toy claims, the engine's running totals and
  leakage guard, the evaluation windows, the LLM step with a stub, the approval, the app), plus
  ruff, mypy and pre-commit hooks; GitHub Actions runs them on every push.

## Assumptions

- Slashed dates are US format (MM/DD/YYYY); the data cannot prove the order (no value has a
  first part above 12).
- A visit belongs to the date the caregiver clocked in; same-day visits are added up; only
  verified visits count (help article).
- Same-day submissions are processed in claim-ID order.
- When a claim is checked, the outcomes of earlier claims are known (adjudication lag ignored).
- Claims to check share the timeline with past claims and use up authorization units if they
  are predicted paid (this explains 12 "authorization used up" denials).
- Summit's whole-hours rule applies to all Summit claims from 1 July 2026 (inferred from
  denials; the LLM pointed out that the amendment limits it to three service codes, which are
  the only codes billed to Summit here).
- Corrected claims (frequency 7) are processed in their own right (help article); none appear
  in the history, so their handling is untested and they are flagged for review.

## Limits

- The data is synthetic and generated by rules, so a rules engine fits it unusually well. Real
  payers are noisier: accuracy must be measured live, not assumed.
- About 2% of denials cannot be predicted from this data.
- The rule schema covers the kinds of rules in this data pack; a genuinely new kind of rule
  needs a developer (by design: the LLM only fills in settings).

## Next steps with the client

1. **Shadow pilot:** run silently next to real billing for one agency and one payer; measure
   first-pass acceptance, days to cash and rework hours against a baseline.
2. **Rules operations:** a named owner per payer; bulletin to live rule within 48 hours using
   the drafting step; one maintained rule set per payer shared by every agency that bills it.
3. **Close the information gap:** read remittance advice and payer letters so "contact payer"
   denials get real reasons; discover undocumented rules from unexplained denials (LLM
   proposes, data verifies, a person approves).
4. **Prevent upstream:** move checks to scheduling and EVV, so authorizations running out or
   unverified visits are fixed before the visit, not at billing.

## How this was built

- Built with **Claude Code** (Claude Opus 5.5), driven step by step: plan, approval, build,
  review in a pull request per step. No other AI tools.
- [`DECISIONS.md`](DECISIONS.md): every decision with its reason, and where the AI was wrong
  and how it was caught. [`CLAUDE.md`](CLAUDE.md): the working agreement and conventions.
  [`docs/lecture_practices.md`](docs/lecture_practices.md): data-wrangling practices from the
  Cambridge *Fundamentals of Data Science* course and where they appear in the code.
- Stack: Python 3.13, uv, polars, pydantic, Streamlit, the Anthropic SDK, ruff, mypy, pytest.
- The API key is read from `ANTHROPIC_API_KEY` only and never stored in code, git or logs.

## Layout

```
src/claimcheck/     ingest, clean, quality | prepare, checks, engine, precedence |
                    evaluate | drafting (LLM), review, drafting_eval | app, cli
config/rules.yaml   payer rules with sources (config/demo/: rules before Harbor's notice)
proposals/          LLM rule proposals and the saved LLM answers (llm_cache/)
reports/            generated reports
tests/              118 tests; fixtures/ holds two test documents written for this project
data/raw/           the synthetic data pack, as received (read-only)
docs/               design sketch, framing, lecture practices
```

Development: `uv run pytest`, `uv run ruff check`, `uv run mypy`, `uv run pre-commit install`.
