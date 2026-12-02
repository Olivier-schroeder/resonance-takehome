# Rule proposal: PY02 from PY02_harbor_bulletin_2026-08.md

**Status: needs approval.** Drafted by claude-opus-5-5 (prompt 2026-12-02.1, saved answer (no API call), 3835 tokens in / 1272 out). Checked by plain code below; applied only after a person approves.

## Checks
- PASS **quotes**: 2 quote(s) found word for word
- PASS **scope**: changed: modifiers
- PASS **overlap**: exactly one rule applies on every date

## What changes (LLM's summary)
- The existing rule that T1019 is billed with modifier U2 on every day now ends with dates of service on 31 August 2026.
- From dates of service on 1 September 2026, T1019 delivered Monday through Friday continues to be billed with modifier U2.
- From dates of service on 1 September 2026, T1019 delivered on a Saturday or Sunday must be billed with modifier U3 instead of U2.

## Exact diff (computed by code)
```diff
- modifiers: service_code=T1019, modifier=U2, days=all
+ modifiers: service_code=T1019, modifier=U2, days=all, effective_until=2026-08-31
+ modifiers: service_code=T1019, modifier=U2, days=weekdays, effective_from=2026-09-01
+ modifiers: service_code=T1019, modifier=U3, days=weekends, effective_from=2026-09-01
```

## Evidence quoted from the document
> To support the state's weekend care differential, from dates of service on **1 September 2026**, personal care (T1019) delivered on a **Saturday or Sunday** must be billed with modifier **U3** instead of U2.
> Weekday T1019 continues to use U2.

## Open questions
- The notice does not say how to bill a T1019 visit that crosses midnight between Friday and Saturday or between Sunday and Monday (e.g. whether the visit start date decides the modifier or the visit must be split).
- The notice does not say whether weekday public holidays are treated as weekend days for the U3 modifier.
- The notice does not say whether U3 applies to any personal care codes other than T1019.

## Impact on real claims (engine replay)
- Past claims whose prediction changes: **36**; now matching the real outcome: **33** (before: 0).
- History accuracy, exact code: 97.2% -> 98.0%.
- Claims to check whose prediction changes: **14**.
- Claims to check flagged for human review: 31 -> 31.

| Claims | Before | After | Count |
|---|---|---|---|
| history | D04 | paid | 26 |
| to_check | D04 | paid | 11 |
| history | D04 | D06 | 5 |
| history | paid | D04 | 3 |
| to_check | D04 | D02 | 2 |
| history | D04 | D02 | 2 |
| to_check | D04 | D06 | 1 |

## Decision

`uv run claimcheck approve proposals/PY02_harbor_bulletin_2026-08-on-rules_before_harbor_notice.yaml --by "<your name>"`
