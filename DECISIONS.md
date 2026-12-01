# Decisions log

What we decided, why, and where the AI (Claude Code) got something wrong and how we caught it.
Newest entries at the bottom.

## 2026-12-01 — Project setup

- **Separate repository**, not inside an existing project: clean history for reviewers.
- **uv** for Python and dependencies (one tool, lockfile `uv.lock` for reproducible installs on
  the demo laptop). **ruff** (lint + format), **mypy --strict**, **pytest**: standard, fast and
  catches errors before the demo does.
- **src layout** (`src/resonance_case/`): tests run against the installed package, not
  whatever happens to sit in the working directory.
- **Case materials and data are not committed** (`case/`, `data/` in `.gitignore`) until we
  have read the brief's guidance on sharing; client-style data should not land in a public repo
  by default.
- **API key only from the environment**; `.env` is git-ignored; tests that call the real API
  are marked `live` and opt-in, so the normal test run and CI cost nothing.
- **CI on GitHub Actions** (format, lint, types, tests) as cheap, visible evidence that it works.
- **Deliberately minimal skeleton**: modules are added once the problem is framed, not guessed
  before reading the case. The package name `resonance_case` is a placeholder we may rename.

## 2026-12-01 — Problem framing (full text: `docs/framing.md`)

- **Scope: pre-submission claim check for the agency billing specialist.** Predict paid/denied
  and the denial code, explain with a cited rule, suggest a fix. Out: appeals, payer-side
  analytics, automatic editing or submission.
- **Rules-based claim checking, no LLM per claim.** The payer rules are crisp (dates, units,
  codes), so code is exact, auditable, free and works offline for the demo. Pushed back on the
  brief's "AI reads the rules for every claim" framing.
- **The LLM maintains the rules.** It drafts rule changes from new payer documents with
  citations; a human approves; the change is regression-tested on the history. A few cached
  calls per document, not thousands per claim.
- **Data quality is its own pipeline step** (validate → clean → report), with explicit decisions
  per issue (8 findings, see framing §5). Main nuance: exact duplicate export rows are dropped,
  but same-key duplicate claims are real D05 cases and are kept.
- **Testing:** replay the history in submission order; anything learned from the history is
  fitted on Jun–Aug and tested on Sep–Oct; report the costly error (predicted paid, actually
  denied) separately. About 1.6% of denials are unpredictable from the data, which caps accuracy.
- **Commit the synthetic data** (`data/raw`) so a fresh clone runs. The guidance allows it;
  the case brief and guidance PDF stay out.

### Corrections so far
- At setup the AI treated the data as potentially sensitive and recommended a private repo and
  no data in git. Reading the guidance showed it is synthetic and meant to be used; reversed.
  Being cautious before reading was right; the decision was revisited once the facts were in.
- Finding Summit's undocumented rule took a second step: the first check showed every
  "amendment 3" denial was a non-whole-hour claim, but 79 such claims were paid. Only then did
  splitting by date of service reveal the effective date (1 Jul 2026). A rule inferred from a
  single cross-tab would have been wrong.
