# Problem framing (approved 2026-12-01)

> The framing as agreed before building. What was built, the final results and the
> assumptions are in the [README](../README.md); how decisions evolved is in
> [DECISIONS.md](../DECISIONS.md) (e.g. the single train/test split became walk-forward).

## 1. The problem in one line
In the history, **29% of claims are denied** (1,099 of 3,830). Almost all of these denials follow
from rules that were knowable before submission: missing EVV, timely filing, authorization,
modifiers and unit maths. Agencies find out weeks later and lose cash and staff time on rework.

## 2. What we tackle, for whom
- **User:** the billing specialist at a home care agency, just before submitting a batch.
- **Job:** for each claim, predict *paid / denied + denial code*. Say why, cite the payer rule,
  and suggest the fix (e.g. "change modifier U2 → U3: Harbor bulletin 2026-08, weekend T1019").
- **Out of scope:** working denials after the fact (appeals), payer-side fraud analytics, payment
  posting, real contracts at scale, and any automatic editing or submission of claims.

## 3. Key judgement: where the AI goes (and where it does not)
The payer rules are crisp: dates, units, codes. Checking a claim is therefore **deterministic
code**. That makes it exact, auditable, free to run and safe to demo offline. Running an LLM on
each claim would be slower, cost money, sometimes be wrong and be harder to defend.

The LLM goes where the work is about reading text and judgement is needed:
1. **Rule maintenance (core AI part).** A payer issues a new bulletin. The LLM drafts the change
   to the structured rule set, with a citation. A human approves it. The change is then
   re-tested against the claims history before it goes live. This is what scales to 180 payers
   with changing rules. It costs a handful of cheap calls per document, cached.
2. **Finding rules nobody wrote down.** Some denials can't be explained by the documented rules.
   These are grouped by remark and the pattern is shown to a human. Example found today: Summit
   "contract amendment 3" denies claims not billed in whole hours for dates of service from
   1 July 2026. It appears in no manual or bulletin. The grouping is deterministic; the LLM only
   summarises a group if it helps.

**Human in the loop:** people approve every rule change. Claims the engine can't call
confidently go to a "review" queue. The tool suggests fixes; it never changes or submits a claim.

## 4. What good looks like (testing)
- **Headline: replay the whole history (3,830 claims) in submission order with document-only
  rules.** Rules taken from manuals and bulletins are not fitted to outcomes, so the whole
  history is fair test data. Report accuracy on paid vs denied and on the denial code, the
  confusion matrix and precision/recall per code. Then look at the claims it gets wrong.
- **Walk-forward validation for anything learned from outcomes.** Learned parts: which code
  the payer reports when several rules break, the undocumented rules, and small judgement calls.
  Expanding window by month of **date of service**: train Jun → test Jul; Jun–Jul → Aug;
  Jun–Aug → Sep; Jun–Sep → Oct. That gives four estimates instead of one, and shows whether
  accuracy holds when rules change.
  - Why by time, not random: random folds would leak (e.g. learn Summit's 1 Jul effective date
    from neighbouring claims) and break order-dependent state (authorization drawdown,
    duplicates). A time split exposes drift instead of hiding it.
  - Why date of service, not submission date: the denial rate per month of service is stable
    (28–30%); by submission month it jumps from 17% to 75%, because late submissions are mostly
    late-filing (D03) denials. Payer rules also take effect by date of service. The running
    state is still computed over the full submission-ordered stream.
- **Ablation.** Documents only → + discovered rules → + learned code order, each measured
  walk-forward, to show what each piece adds.
- **Uncertainty.** Bootstrap confidence intervals; per-code metrics always shown with counts
  (some codes have < 40 cases).
- **The true holdout is `claims_to_check`.** It has no labels, so we can't measure accuracy on
  it, and we never tune on it (not even indirectly, e.g. nudging rules until its predicted denial
  rate matches the history). Resonance can compare our predictions on the day (data README);
  presumably against outcomes it knows, as it generated the data, but that is not stated. It
  also has cases the history never shows: 14 corrected claims (frequency 7, handled only per the
  help article) and dates of service up to 10 Nov (history ends 20 Oct). We name these
  untested areas in the presentation.
- **Known ceiling.** 61 denials ("contact payer", "under review") can't be predicted from the
  data: about 1.6% irreducible error.
- **Business metric.** Dollars that would have been caught before submission. The costly error
  is "predicted paid, actually denied" (lost cash), so we report that error separately.
- **Deliverable:** `predictions.csv` (`claim_id,status,denial_code`) for the 546 claims to check,
  committed with the code so Resonance can compare it without running anything.

## 5. Data quality (first-class pipeline step: validate → clean → report)
| # | Finding | Decision |
|---|---|---|
| 1 | 32 exact duplicate rows in `claims_history` (export artefact) | Drop. But claims with the same patient, service, date and payer are **real duplicate claims** (D05): keep them |
| 2 | Payer in 9 spellings ("PY01", "NORTHWIND HP", "Northwind Health Plan", ...) | Explicit map to 3 IDs; fail loudly on an unknown name |
| 3 | ~12% of dates are `MM/DD/YYYY`, the rest ISO | Parse both. No value has a first part > 12, so day/month order can't be proven from the data; assume US format (US business) and say so |
| 4 | `service_code` has trailing spaces (~5%); `modifier` has spaces and lower case (~10%) | Trim and upper-case. Check that payers did not deny `" u2"` as invalid; if they did, the raw value is the signal |
| 5 | Missing `auth_id` (84 history, 9 to check) | Not an error: it's the D07 signal. Keep as null |
| 6 | Labels: 12 claims with the amendment-3 remark coded D99, not D10; two remark wordings each for D01 and D08 | Report it; use the remark to understand, the code to score |
| 7 | EVV: 191 visits cross midnight; 8 patient-service-days have several visits | Visit belongs to the clock-in date; add visits up per day (per help article) |
| 8 | Submission dates of history and to-check overlap (to 2027-01-31 vs from 2026-08-24) | Authorization drawdown and the daily maximum need one combined stream ordered by submission date |
| ✓ | Checks passed: billed = units × rate (T1019 6.10, T1005 4.80, S5125 5.40); paid = billed or 0; no submission before date of service; every auth_id exists and matches patient, payer and service | Turn these into automated checks |

## 6. Rules found (each will cite its source)
Payer-specific rounding (Northwind 8-minute rule; Harbor and Summit whole units only). Timely
filing: Northwind 30 days, 45 for dates of service from 1 Aug (bulletin); Summit 60; Harbor none.
Harbor: T1019 needs U2, U3 on weekends from 1 Sep (bulletin), and a 32-units-per-day maximum.
Summit: whole hours from 1 Jul (undocumented). Every payer: verified EVV, authorization present,
in force, matching and with units remaining, and no duplicates.

## 7. Plan (~3.5 h of your time)
1. Load, clean, validate, data-quality report — 45 min
2. Rule engine + rule set as config with citations — 60 min
3. Replay against history, error analysis, `predictions.csv` — 45 min
4. LLM rule drafting from a bulletin, with human approval — 30 min (first to cut)
5. Demo UI (Streamlit: claim queue → reasons, citation, fix) — 30 min
6. README, design sketch, DECISIONS — 30 min
