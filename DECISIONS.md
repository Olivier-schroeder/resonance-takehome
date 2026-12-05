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

## 2026-12-01 — Working agreement and lecture practices

- **`CLAUDE.md` in the repo** holds the working agreement and conventions, so every Claude Code
  session follows them (the guidance invites sharing it).
- **Data wrangling follows Fundamentals of Data Science, Lecture 2** where it fits; the mapping
  of used and deliberately skipped practices is in `docs/lecture_practices.md`.
- **Git: branch per step → PR → Olivier reviews → merge**, the lecture workflow. This reverses
  the AI's earlier advice to commit straight to `main` "because it's a solo project". A PR per
  step gives a natural review point for "understand every line we ship" and a visible history
  of how the build progressed.
- **Pre-commit hooks plus CI** (lecture: hooks catch errors before the commit, Actions catch
  them for every push, whoever pushes). The hooks exclude `data/raw`: an end-of-file or
  whitespace "fix" would silently alter the immutable raw data.
- **Hook versions came from the AI's memory and were out of date** (ruff v0.8 vs v0.17,
  legacy hook id `ruff`). Caught by running `pre-commit autoupdate` and reading the hook
  output; fixed.

## 2026-12-01 — Validation design (challenged by Olivier)

- **Olivier asked why we train on Jun–Aug and test on Sep–Oct**, and whether change over time
  is a risk. Taking the question apart showed the AI's single split was weak:
  - It gave one noisy estimate (D05 has only 27 cases, D04 37).
  - Harbor's weekend U3 rule (from 1 Sep) only ever appeared in the test window.
  - It never said which date to split on.
- **New design** (framing §4):
  1. Headline = full-history replay with document-only rules (nothing fitted, so no leakage).
  2. Walk-forward, expanding-window validation by month of date of service, only for the few
     parts learned from outcomes.
  3. Ablation (documents only → + discovered rules → + learned code order).
  4. Bootstrap confidence intervals.
  5. `claims_to_check` as the untouched holdout.
- **Split on date of service, not submission date.** Checked in the data: the denial rate per
  month of service is a stable 28–30%; per submission month it runs 17% → 75%, because late
  submitters are mostly D03 denials. A submission-date split would make test months look
  different for a reason unrelated to the rules.
- **Kept a time split, not random folds.** Random folds would leak effective dates and break
  order-dependent state. A time split exposes drift, which is exactly what a rules system
  facing changing payer rules has to survive.

## 2026-12-01 — What happens to `claims_to_check` on the day

- **Correction: the AI wrote "Resonance scores it" as if it were fact.** The data README only
  says a `predictions.csv` "lets us compare approaches on the day"; the guidance says nothing
  about scoring. Olivier asked what happens on the day, which exposed the overstatement.
  Framing now separates what is stated from what is inferred.
- **"Never tune on it" made concrete:** no indirect peeking either (e.g. adjusting rules until
  its predicted denial rate matches the history). Legitimate uses: data-quality checks,
  pipeline robustness, the live demo.
- **Known untested areas** to name on the day: 14 corrected claims (frequency 7; none in the
  history) and dates of service after 20 Oct.
- **`predictions.csv` will be committed** with the code, so Resonance can compare it directly.

## 2026-12-01 — Step 1: ingest, clean, validate

- **Read everything as text, parse explicitly.** No type inference: dates come in two formats,
  and an inferred type could differ between files.
- **Trim + upper-case modifiers: checked against outcomes first.** Harbor paid 42 claims with
  a messy modifier (`" U2"`, `"u2"`); the 4 messy-modifier D04 denials had the wrong modifier
  anyway. Payers treat them as the same code, so normalising does not erase a signal.
- **Record every change; quarantine instead of guessing.** Each cleaning rule counts the
  values it changed; a row with a missing or unparseable required value is set aside with a
  reason. On the real data: 0 quarantined.
- **Three severities.** error = broken expectation (CLI exits 1); warning = affects results;
  info = noted, often a denial signal kept on purpose (missing `auth_id` → D07).
- **Joins checked as in the lecture:** `validate="m:1"` plus a row-count check.
- **Report committed** (`reports/data_quality.md`) so reviewers can read it without running
  anything; regenerated by `uv run claimcheck quality`.

### Corrections in step 1
- **Duplicate check counted both claims of a pair.** The first version flagged every claim
  sharing patient, service, date and payer: 60 in the history. But the first claim of a pair
  is the legitimate original; only the repeat is a duplicate (30, against 27 D05 denials). It
  also missed claims to check that repeat a past claim. Caught by comparing the report with
  the D05 count in the history. Fixed: one submission-ordered stream of both files; only a
  new claim after an earlier one counts (history 30, to check 34).
- **mypy rejected the toy-frame builders** (`dict` is invariant); used `Mapping`, as mypy
  suggested. **An `assert` guarded the join in library code**; asserts vanish under
  `python -O`, so it raises a `ValueError` instead (flagged by ruff).
- **A shell edit by the AI broke `cli.py`** (a `sed` replacement turned `"\n"` into a real
  line break: syntax error). The command chain stopped before the commit, so nothing broken
  was committed; fixed with a proper edit. Lesson: exact multi-character edits go through the
  editor tool, not `sed`.
- **The pre-commit hook caught the generated report ending in two newlines.** Letting the
  hook patch the file would be undone on every regeneration; the generator was fixed instead.
- **Open lead for step 2:** 36 D08 denials say "Auth/service mismatch", yet no claim's
  authorization is for another patient, payer or service. Their cause is still unknown.

## 2026-12-01 — Step 2: rules engine

**Evidence first.** Before designing, every documented rule was prototyped against the 3,830
past outcomes. Findings that shaped the design:
- No paid claim breaks any rule: the documented rules plus Summit's whole-hours rule explain
  every denial except the 61 "contact payer / under review" ones.
- **D08 puzzle solved:** all 70 D08 denials have a date of service outside the authorization.
  "Auth/service mismatch" is a second wording, not a second cause.
- **The two files are one timeline:** 12 authorization-exhausted (D02) denials were only
  explained once earlier claims *to check* were counted as using units. So one stream in
  submission order, actual outcomes for past claims, predicted outcomes for claims to check.
- **The payer's reporting order differs by payer:** Summit reports authorization problems
  before units problems; Northwind and Harbor the reverse.

**Design (approved):**
- Rules are **plain Python, one function per denial code**, returning reason, fix and source.
  Data wrangling stays in polars (`prepare.py`); business rules in readable functions.
- **All failures are reported**; the predicted code is the payer's top-priority one, so the
  biller can fix everything in one go.
- **`config/rules.yaml`**: every payer setting with its source; strict pydantic schema
  (unknown keys, bad values, a priority missing a code are rejected): the guardrail for the
  LLM step.
- **Priority learned by counting** head-to-head results (`precedence.py`), written into
  `rules.yaml` for review; a test fails if config and history disagree.
- **Review flags**: corrected claims (none in the history) and anything resting on the
  undocumented Summit rule (31 of the 546 claims to check).
- In-sample replay: 98.4% status, 98.0% denial code. **Not the headline**: the priority order
  and Summit rule were fitted on the same data, and the data was generated by rules. Honest
  numbers come from walk-forward (step 3).

### Corrections in step 2
- **Ranking by wins minus losses broke direct evidence.** The first learner put D09 above D10
  for Summit although D10 won all 12 head-to-head cases. Caught by comparing learned and
  hand-set orders. Fixed: a rule goes above every rule it beat; scores only break cycles.
- **Fixes contradicted each other.** "Reduce to 19 units" (D09) at Summit would trigger D10
  (whole hours). Caught reading sample explanations. Fixed with one `billable_units` helper
  both fixes use (suggests 16).
- **Hand-picked order vs learned order:** the AI's eyeballed order was 1 claim better
  in-sample (98.04% vs 98.02%). Kept the learned one: the hand order was fitted by eye on all
  the data, which walk-forward validation exists to prevent. The evidence is circular here
  (D02 > D03 > D05 > D06 > D02), so any order misses one claim.
- **One past claim predicted denied but paid (C012372):** a claim to check submitted earlier
  is predicted paid and uses 8 authorization units; in reality it probably was denied. We
  could infer that from later past outcomes, but that is information from after its
  submission date: leakage. Accepted as an honest error.
- **Test bugs caught by failing tests:** a toy "later" claim had the same patient, service and
  date as the earlier one, so the engine rightly called it a duplicate; the learner returned
  nothing for a payer with no paired evidence (now: default order).

## 2026-12-02 — Step 3: evaluation

**Design details (within the approved testing plan):**
- **Ablation in three variants:** V1 payer documents only (neutral code order D01..D10);
  V2 + Summit's inferred whole-hours rule; V3 + the learned payer priority order.
- **An inferred rule must be earned per fold:** V2/V3 use the whole-hours rule only if the
  training months contain at least 3 such denials. June has none (the rule starts 1 July), so
  the July test runs without it: the same month of misses reality would have had.
- **Training data = outcome knowable before the test month:** date of service *and*
  submission both before the month starts (tested).
- **Reference points:** an "everything paid" baseline (71.0%) and the full-history replay
  with documents only (nothing fitted: 97.6% / 95.3%).
- **Metrics:** paid/denied and exact-code accuracy with bootstrap 95% CIs (1,000 resamples),
  precision/recall per code, the most frequent errors, and errors in dollars. The costly
  error (predicted paid, actually denied) is reported separately from false alarms.

**Results (walk-forward, Jul-Oct, 3,042 claims):** V3 98.1% paid/denied (CI 97.6-98.6%),
97.4% exact code (CI 96.8-97.9%). Most of the accuracy comes straight from the documents
(V1: 97.4% / 94.9%); the inferred rule adds 0.7 points on paid/denied, the learned order
2 points on the code. $86k of $92k denied is caught before submission, $69k of it fixable;
1 false alarm ($38). Misses: 51 unexplained D99, 6 whole-hours denials in July (rule not yet
known: drift, visible by design), a few code-order cases in early folds.

### Corrections in step 3
- **Duplicate column name** (`status` twice in one polars select) crashed the first run;
  aliased.
- **Patching code by script failed again** (a string match). Rewrote the section in full
  instead; same lesson as step 1: no fragile text surgery on code.
- **ruff flagged en dashes** in report text (ambiguous with hyphens); replaced.
- **A function named `test_claims` in library code** would be collected by pytest if a test
  imported it; renamed `claims_in_month`.

## 2026-12-02 — Step 4: LLM drafts rule changes, a person approves

**Design (approved after Olivier asked what the LLM really does):** the LLM translates a payer
document into the structured settings the engine runs on. It writes *data within a schema*, not
code, and decides nothing. Reasons: a billing expert can review a settings change ("45 days
from 1 Aug"), an engineer is needed for code; a settings error is bounded by tested logic, a
code error is not; bulletins are frequent, new kinds of rules are rare (those get code via a
reviewed PR, as this project was built).
- **One file holds the LLM** (`drafting.py`): Claude Opus 5.5 (few calls, correctness matters,
  cents per call), structured output in the engine's own `PayerRules` schema, effort `medium`,
  server-side refusal fallback on; a refusal or truncated answer fails closed.
- **Plain-code checks** (`review.py`): quotes must appear word for word in the document; the
  name and learned priority order are locked; exactly one modifier rule and filing period on any
  date (catches the naive "add a U3 rule" answer that leaves two rules on weekends); then an
  impact replay on real claims. Only a passing proposal can be approved.
- **Approval** writes only the changed settings into the rules file it was drafted against,
  keeps comments and quoting, re-validates the whole file (restores it on failure), records who
  approved, and refuses stale proposals (the payer's rules changed since the draft).
- **Every answer is cached** by model, prompt version, document and rules: the demo and tests
  run offline; nothing is paid twice.
- **Evaluation of the LLM step:** four documents with a known right answer: the two real
  bulletins (starting from the rules before each), a Summit amendment and a no-change notice
  (both test documents written for this project, labelled as such). Compared by behaviour
  (required modifier and filing limit on every service and date), so equivalent wording counts.
- **Demo:** `config/demo/rules_before_harbor_notice.yaml` (rules before the weekend-U3 notice).
  Without that notice, 26 correctly billed weekend claims would be wrongly denied; the replay
  shows 36 past predictions change, 33 now right (0 before).

### Corrections in step 4
- **Approving rewrote 44 unrelated lines of `rules.yaml`** (ruamel dropped the quotes around
  every `source`), then wrote empty values as blanks instead of `null`. A reviewer could not
  have seen what was approved. Caught by a test asserting that an approval changes only its own
  lines; fixed (preserve quotes, write `null`).
- **Library `assert`, a stray helper, an unused variable, curly-quote characters**: caught by
  ruff; the curly quotes are intentional (quote matching), so that line is marked as such.
- **The API key was not set in this environment.** The code was built and tested offline with
  a stub. For the live run, Olivier saved the key in a file outside the repo
  (`~/.secrets/`); it was loaded only into the one command's environment, never printed, and
  checked absent from every saved file.

- **Generated proposal files had trailing spaces and Windows line endings** (ruamel wraps long
  text at 100 characters). The pre-commit hook blocked the commit; fixed in the generator (no
  wrapping, LF on every platform), not by letting the hook patch the output.
- **A scripted code edit failed a third time** (escaping inside a heredoc); its own safety check
  stopped it before writing. Rule adopted: code edits only through the editor tool.

### Live result (2026-12-02)
- **4 of 4 cases right**, all plain-code checks passed (`reports/rule_drafting_eval.md`).
  4 calls, 15.5k tokens in / 3.2k out: about **$0.13** on Claude Opus 5.5.
- The Harbor answer did the hard part right: it *ended* the old "always U2" rule on 31 Aug
  instead of adding a conflicting U3 rule.
- **The open questions were useful, and one exposed a gap in our design**: Summit's amendment
  limits whole hours to three service codes, but our `billing_increment` setting has no
  service-code scope. Not fixed now (all Summit claims use those three codes); it is the kind of
  "schema too narrow" signal that should grow the schema. Harbor's questions (visits crossing
  midnight into the weekend, public holidays) are real policy questions for a billing lead.
- The demo proposal replays the saved answer with no key; a dry-run approval on a copy makes the
  demo rules behave exactly like the hand-written live rules.

## 2026-12-02 — Step 5: demo app

- **Streamlit, four screens, one per user** (billing specialist, rules owner, manager,
  analyst). The app only displays and triggers existing functions; no logic lives in it, so
  what the demo shows is what the tests test.
- **Biller first:** headline numbers (546 claims, 169 predicted denied, 116 fixable, 31 for
  review), claims sorted by money at risk, click a claim for every broken rule with its reason,
  fix and source.
- **The approval runs in the app**, by name, with the same checks as the command line; tested
  end to end in a real browser, then the demo files were restored with git.
- **Tested with Streamlit's AppTest** (runs the app without a browser): it starts without
  errors and shows the engine's numbers and the demo proposal.

### Corrections in step 5
- **Found by looking at the real screens, not by tests:** money shown with a green "up" arrow
  (read as an increase), dates with "00:00:00", unformatted amounts, oversized report
  headings, and a proposal page still saying "needs approval" after approval. All fixed.
- **A confusing explanation surfaced in the demo:** "Member already has 0 paid units ... the
  daily maximum is 32" for a claim that alone bills 36 units. Now: "Bills 36 units in one
  day; the daily maximum is 32." (tested).
- **The preview tool started a server from Olivier's other project** (it reads that project's
  launch file). Stopped at once; the app was run directly instead.

## 2026-12-02 — Design sketch and final README

- **Design sketch as an SVG in the repo** (`docs/design_sketch.svg`): GitHub shows it inline
  in the README and it opens offline. Three bands in the order of the presentation: checking
  claims (plain code), keeping rules current (LLM proposes, code checks, a person decides),
  evidence and next steps. Colour shows who does what: code, LLM, person.
- **Checked by measurement, not by eye:** the browser pane was too small to judge, so a script
  in the page measured all 78 text lines against their boxes (none overflow).
- **README rewritten as the submission document:** problem and scope, how to run (no key
  needed), what it does, where AI is and is not used, results in accuracy and dollars,
  assumptions, limits, next steps, how it was built. Every link and number checked against the
  repository before committing.

## 2026-12-03 — Next steps drawn into the design sketch

- **Why:** a list of next steps under the sketch says *what*; boxes placed where they plug in
  show *how* the design grows (same engine run earlier, same approval loop fed by more sources).
- **Guardrail against overclaiming:** next steps are dashed, unfilled, grey and tagged NEXT, with
  a legend entry "Next step (not built)" and a line under the sketch in the README. A reader
  skimming the picture must not think the alerts exist.
- **Four, not all eight from the private target design:** alerts at scheduling (largest value:
  prevent, not catch), inside the billing screen (what the product would look like), rule
  discovery (the automated version of how Summit's rule was found) and monitoring (turns a
  one-off evaluation into an ongoing guardrail). Left out to keep the built system readable:
  remittance advice, appeal drafts, contract reading, a shared rule library across agencies.
  The pilot and a named rules owner stay as text: they are rollout, not parts of the system.
- Checked in the browser at full size for overlaps.
- **Revised the same day into three parts** (Olivier's structure): (1) an overview of four
  things the system can do along a claim's life (A prevent, B check, C learn, D maintain),
  showing the focus on B and D; (2) the built design, renamed `design_2_built.svg`; (3) the
  bigger picture for A and C. Claude's adjustments, agreed before building:
  - no next step drawn twice: design 2 keeps only next steps inside B and D (billing screen,
    more documents, shared rule library) and small "→ A" / "← C" links where the others
    attach; A and C are detailed only in design 3;
  - C is labelled "done once", not "not built": the learned priority order and Summit's
    inferred rule already came from outcomes, offline and reviewed by a person;
  - one visual rule across all three: fill colour = who does the work, dashed = not built.
- Checked by script in the browser: no text overflows its box or overlaps other text or a
  badge, in all three drawings.

## 2026-12-02 — Fix: one consistent unit figure for all unit fixes

- **Found while preparing the demo, by reading real output:** claim C021703 (Harbor, 36 units)
  got two fixes that contradicted each other: "reduce to 35 units" (verified time) and "bill at
  most 32" (daily maximum). Step 2 had coordinated verified time and whole hours, but not the
  daily maximum or the authorization balance.
- **Fix:** each check keeps its own reason; the engine computes one recommended figure, the
  smallest of verified time, the billing increment, units left on a *valid* authorization and
  room under the daily maximum, rounded down to the increment, and every unit fix (D02, D06,
  D09, D10) names it. An invalid authorization's balance is ignored, since the biller will
  switch authorizations anyway. Predictions are unchanged; 79 claims' fix text changed.
- **A second issue surfaced on the way:** the evaluation report's "most frequent errors" table
  was not reproducible (three errors tied at one claim each; which appeared depended on polars'
  internal order). Added a tie-breaker; two runs now give identical bytes.
- Tests: tightest-limit, whole-hours rounding, invalid authorization ignored, fixes rewritten
  consistently, and a regression test for the C021703 case (118 tests).

### Corrections so far
- At setup the AI treated the data as potentially sensitive and recommended a private repo and
  no data in git. Reading the guidance showed it is synthetic and meant to be used; reversed.
  Being cautious before reading was right; the decision was revisited once the facts were in.
- Finding Summit's undocumented rule took a second step: the first check showed every
  "amendment 3" denial was a non-whole-hour claim, but 79 such claims were paid. Only then did
  splitting by date of service reveal the effective date (1 Jul 2026). A rule inferred from a
  single cross-tab would have been wrong.

## 2026-12-04 — Group case (option 2, open shifts): data cleaning

Assessment-day group case, kept apart from the take-home code: package `src/shifts/`, raw data
in `option2_open_shifts/` (never changed), clean tables in `option2_open_shifts/clean/`.

- **Split of the work.** Cleaning → eligibility (hard rules: agency, status, skills,
  certifications on the day, language, required gender, blocked caregivers, distance, clashes,
  hours) → prediction (who will accept and fits best) → outreach. Eligibility hands prediction
  the allowed candidates; prediction ranks them. Cleaning fixes formats only; no policy in it.
- **Same conventions as the take-home:** read every CSV as text, parse explicitly, record every
  change, quarantine instead of guessing, anti-join every ID.
- **Availability notes parsed with three regex templates, not the LLM.** The 38 notes follow
  exactly three templates; plain code covers all of them, is exact and testable. A note that
  matches none is quarantined (that caregiver then has no availability), not interpreted.
  Corrects my own first suggestion to use an LLM for the notes.
- **Every open shift is also a row in `schedule_week`**, under the caregiver who called out.
  Flagged as `is_open_shift`, so eligibility doesn't treat that slot as busy.
- **Certifications as a long table** (caregiver × certification × expiry date), so "valid on
  the day of the shift" is one filter. 15 had already expired by 30 Nov; 1 expires within the
  two shift days. Whether a cert expiring on the shift's day counts as valid is eligibility's
  call.
- **`call_out_reason` is kept as written** ("sick kid" and "Childcare" stay distinct): merging
  them is interpretation, and nothing downstream needs it.
- Result on the real data: no errors, nothing quarantined. 27 tests (parsers, toy pipeline,
  real data).

## 2026-12-04 — Option 2: open-shift caregiver ranking (`src/shiftmatch/`)

- **What it does.** `rank_caregivers(data, patient_id, start, end, location=None)` returns
  ranked candidates (score 0–100, score parts, flags) plus every excluded caregiver with each
  rule they fail. `shiftmatch open-shifts` runs it for the 45 open shifts and writes
  `reports/open_shift_rankings.csv` for a scheduler. Plain code only, no LLM: the policy is
  crisp, and the only free text (38 availability notes) follows 3 templates that regex covers.
- **Two stages.** Hard rules from the README policy remove caregivers (agency, active, not the
  caller-out, not blocked, skill, certs valid on the day, language, required gender, ≤25 km,
  declared availability, no clash incl. 30 km/h + 10 min travel, weekly hours). The rest are
  scored on continuity with the patient (30), smoothed acceptance rate (20), no-shows (15),
  responsiveness vs time until the shift (10), distance (10), preferred gender (10) and hours
  headroom (5). Weights are in `config/shift_scoring.yaml`.
- **Weights are judgement, not fitted.** `caregiver_history` has 90-day totals only, with no
  offer-level outcomes, so there is nothing to validate a ranking against. Tests check
  instead that every candidate meets policy (re-checked independently) and that the ordering
  behaves (familiar, closer, preferred-gender caregivers rank higher).
- **Data decisions.** Data copied to `data/raw/option2_open_shifts/`; the original folder is
  kept. Any of PCA/HHA/CNA covers a PCA patient; HHA needs HHA or CNA (confirmed with the
  user). Cert expiry dates come in two formats (ISO and US `MM/DD/YYYY`), and a cert expiring
  on the shift day still counts as valid. Acceptance is smoothed toward the pool rate (10
  pseudo-offers), so 1-of-1 doesn't beat 45-of-50.
- **Caught: open shifts are still in the schedule.** All 45 called-out visits remain in
  `schedule_week.csv` under the caregiver who called out. Left in, they would make those
  caregivers look busy for the slot they just freed and count toward their weekly hours.
  They are dropped on load, and a test asserts this.
- **Caught: useless near misses.** The first version listed "other agency" and "doesn't speak
  Mandarin" as near misses for unfilled shifts. Near misses are now limited to rules a
  coordinator can negotiate (availability, clash, distance, hours); patient-safety rules never
  count.
- **Result: 35 of 45 shifts have at least one candidate.** For the other 10, nobody qualifies
  because of language (Mandarin, Ukrainian), a required male caregiver (only 19 of 140 are
  male), cert combinations (e.g. Dementia + Diabetic care), or every qualified caregiver
  living more than 25 km away. These go to a coordinator, with near misses where any exist.
- **Out of scope:** assigning one caregiver per shift. Shifts at the same time can share a top
  candidate, and resolving that is the scheduler's job.

## 2026-12-04 — Open shifts in the web app: `shifts` filters, `shiftmatch` scores

- **One pipeline.** `shifts.clean` → `shifts.eligibility` → `shiftmatch` score and rank
  (`shiftmatch/pipeline.py`). The app's new **Open shifts** tab and `shiftmatch open-shifts`
  both call it. The group's eligibility step decides who may cover; shiftmatch's own rules
  now only explain exclusions and find near misses.
- **Placed as a tab in the claimcheck app** (the user's choice), even though the cleaning
  entry keeps the group case apart. It is the last tab, so the claimcheck screens and their
  tests are unchanged apart from the tab list.
- **Two copies of the rules, checked against each other.** Rather than trusting either copy,
  `rank_caregivers(allowed=...)` reports every caregiver the two disagree on. The app warns
  and the CLI prints them. On the real data both pick the same 150 (shift, caregiver) pairs,
  and a test pins that.
- **Caught: stale report.** `reports/open_shift_rankings.csv` had been written before near
  misses were narrowed to negotiable rules, so it still listed e.g. "doesn't speak Mandarin".
  Regenerated. The ranked rows were identical; only the near-miss notes changed.
