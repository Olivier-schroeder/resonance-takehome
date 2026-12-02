# Lecture 2 practices → this project

Source: *Fundamentals of Data Science*, Lecture 2 (Code collaboration & Data wrangling),
Michaelmas 2026. This page tracks which practices we use, where, and which we deliberately skip.
The "Where in the code" column is filled in as we build.

## Used
| Lecture practice | How we apply it | Where in the code |
|---|---|---|
| Git branches → PR → review → merge | One branch per build step; Olivier reviews each PR before merge | GitHub PRs |
| `.gitignore` for keys and data | `.env` ignored; only the synthetic raw data is committed | `.gitignore` |
| Pre-commit hooks (ruff, mypy) | ruff check + format, mypy, whitespace/YAML/private-key checks | `.pre-commit-config.yaml` |
| GitHub Actions vs pre-commit | Both: hooks locally, the same checks in CI for every push | `.github/workflows/ci.yml` |
| Polars over pandas | All wrangling in polars (lazy where useful) | `src/claimcheck/` |
| Tidy format: one row per observation | Observation level per table; 32 duplicate export rows dropped so each claim is one row | `clean._Cleaner.drop_exact_duplicates`; error check "claim_id not unique" |
| Aggregate to the right level (household `group_by` example) | EVV visits aggregated to patient × service × date (sum of minutes, verified only) before joining to claims | `prepare.visits_per_day` |
| Toy data frames for development and testing | Every check and cleaning rule tested on tiny hand-built frames | `tests/toy.py`, `tests/test_clean.py`, `tests/test_quality.py` |
| Keep the client's variable names; keep a mapping dict | Original column names kept; payer-name mapping as a dict constant | `clean.PAYER_IDS` |
| Hard-coded values in CAPITALS at top; settings in config YAML | Rates and mappings as constants; payer rules in `rules.yaml` | `clean.DATE_FORMATS`, `quality.RATE_PER_UNIT`, `config/rules.yaml` |
| String processing | Trim and upper-case codes and modifiers; regex for remark checks | `clean.normalise_code`, `quality.check_labels` |
| Dates: string → date with an explicit format; extract parts | Two explicit formats (ISO, US); visit date = clock-in date; weekday for Harbor's weekend U3 rule (our "seasons") | `clean.parse_date`, `clean._clean_evv` |
| Merges: expect the row count, check it, inspect unmatched keys | Left join with `validate="m:1"` and a row-count check; anti-joins for unknown keys | `quality.check_auth_links`, `quality.check_corrections`, `prepare._checked_left_join` |
| Concatenating tables: columns must match exactly | History and to-check claims stacked into one submission-ordered stream with a `source` column | `quality.check_duplicate_claims`, `prepare.claim_stream` |
| Missing values: represent appropriately, decide later | Empty → null; no imputation; unfixable rows quarantined with a reason; missing `auth_id` kept as the D07 signal | `ingest.read_csv_as_text`, `clean._Cleaner.quarantine` |
| Data leakage | Labels (`status`, `denial_code`, `remark`, `paid_amount`) never used as inputs. Learned parts validated walk-forward by month of date of service (no random folds); `claims_to_check` never used for tuning | `engine.run` (a claim's own label is read only after its verdict); `evaluate.known_before` (training = date of service and submission before the test month); `tests/test_engine.py`, `tests/test_evaluate.py` |
| Claims case study: define the label for automation | Target = "paid on first submission". A corrected claim (frequency 7) is a rework, like "accepted after the payment was decreased" in the lecture | |

## Deliberately not used
| Lecture practice | Why not |
|---|---|
| Forking, merge-conflict resolution | Solo repository; resolved as needed if it ever happens |
| Wide → long (`melt`) | The data is already long |
| One-hot encoding / ICD-style feature aggregation | No ML model: payer rules are explicit, so a rules engine is exact and auditable |
| Imputation (forward fill, mean) | Imputing billing fields would invent data; a missing value is itself a finding |
| Sentiment / text analysis | Remarks are labels (leakage) and come from a fixed list; at most used to explain denials, not to predict |
