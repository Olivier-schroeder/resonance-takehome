# shiftmatch: integration guide

Ranks caregivers to cover a patient's visit. A scheduler calls it for each open shift and
offers the shift to the returned candidates in order. It is plain, deterministic code with no
LLM or network calls, and the same inputs always give the same ranking.

## Quick start

```bash
uv run shiftmatch rank P00041 2026-12-01 11:30 14:45          # one visit
uv run shiftmatch rank P00041 2026-12-01 11:30 14:45 --lat 40.0 --lon -75.1 --exclude C0058
uv run shiftmatch open-shifts --out reports/open_shift_rankings.csv   # all open shifts
```

```python
import datetime as dt
from shiftmatch.load import load
from shiftmatch.rank import rank_caregivers, rank_open_shift

data = load()  # reads data/raw/option2_open_shifts/
ranking = rank_caregivers(
    data,
    patient_id="P00041",
    start=dt.datetime(2026, 12, 1, 11, 30),
    end=dt.datetime(2026, 12, 1, 14, 45),
    location=None,  # (lat, lon); defaults to the patient's home
    exclude=frozenset(),  # caregiver IDs to leave out, e.g. whoever called out
    now=None,  # when the shift was reported; makes reply speed count more
)  # when the shift is close
# For a row of open_shifts.csv, rank_open_shift(data, shift) sets exclude and now for you.
```

## How it fits with `shifts` and the web app

```
shifts.clean -> shifts.eligibility (who may cover) -> shiftmatch (score, rank, explain)
```

- `shiftmatch.pipeline.rank_all()` runs this chain for every open shift. The web app's
  **Open shifts** tab (`uv run claimcheck app`) and `shiftmatch open-shifts` both use it, so
  they always show the same ranking.
- `shifts.eligibility` decides who may cover. `shiftmatch` scores only those caregivers. Its
  own rules then serve only to say *why* everyone else is excluded, and to find near misses.
- Any caregiver the two rule sets disagree on is listed in `ranking.disagreements`. The app
  shows a warning and the CLI prints one; a disagreement is never resolved silently. On the
  current data they agree on all 45 shifts (`tests/test_shiftmatch_real.py`).
- To use your own eligibility step, pass `allowed=frozenset({...})` to `rank_caregivers` or
  `rank_open_shift`.

## Inputs

| Argument | Required | Meaning |
|---|---|---|
| `patient_id` | yes | Must exist in `patients.csv`. Its agency, language, care needs, certificates, gender rule and blocked list drive the hard rules. |
| `start`, `end` | yes | The visit's start and end. The visit must start and end on the same day. |
| `location` | no | Where the visit happens. Used for the 25 km limit, travel time and the distance score. Defaults to the patient's home. |
| `exclude` | no | Caregivers never to offer, e.g. the one who called out. |
| `now` | no | When the shift became open. If given, a slow replier scores lower when the shift is soon. |
| `settings` | no | Overrides `config/shift_scoring.yaml` (e.g. for tests). |
| `allowed` | no | Caregivers an upstream eligibility step allows. If omitted, shiftmatch's own rules decide. |

## Output: `Ranking`

**`ranking.candidates`**: caregivers who pass every hard rule, best first. Equal scores are
ordered by caregiver ID, so the order is stable.

| Field | Meaning |
|---|---|
| `caregiver_id`, `name` | Who. |
| `score` | 0–100, the weighted mean of `parts`. Use it to compare candidates for the same shift, not across shifts. |
| `parts` | Each component, 0–1: `continuity`, `acceptance`, `no_shows`, `responsiveness`, `distance`, `gender_preference`, `hours_headroom`. |
| `flags` | `needs_overtime_approval`: this shift takes them over their weekly maximum, so a coordinator must approve before offering it. `text_first`: their note asks to be texted rather than called. |
| `distance_km` | Straight-line distance from their home to the visit location. |
| `visits_together` | Their visits to this patient in the last 12 months. |

**`ranking.excluded`**: everyone else. `rules` holds the names of the rules they fail and
`reasons` the readable details (one per rule). Every failed rule is listed, not just the first.

**`ranking.disagreements`**: caregivers on whom the upstream `allowed` list and shiftmatch's
rules disagree (always empty when `allowed` isn't given). Excluded caregivers that only the
upstream step rejected appear with rule `upstream`.

**`ranking.near_misses()`**: excluded caregivers who fail exactly one *negotiable* rule
(`availability`, `schedule`, `distance` or `hours`). When `candidates` is empty, these are the
names to escalate to a coordinator. Failing any other rule never makes a near miss.

### Rule names

| Rule | Fails when | Negotiable |
|---|---|---|
| `agency` | caregiver is from a different agency than the patient | no |
| `status` | not `active` (on leave, inactive) | no |
| `called_out` | in `exclude` | no |
| `blocked` | patient asked not to see them again | no |
| `skill` | HHA patient without an HHA or CNA caregiver (PCA patients accept PCA, HHA or CNA) | no |
| `cert` | a required certificate is missing or expired before the shift date | no |
| `language` | doesn't speak the patient's language | no |
| `gender` | patient *requires* a gender the caregiver doesn't match | no |
| `distance` | more than 25 km from the caregiver's home | yes |
| `availability` | outside their declared hours for that weekday | yes |
| `schedule` | overlaps a visit, or not enough travel time to or from an adjacent one | yes |
| `hours` | over the weekly maximum and doesn't accept overtime | yes |

## CSV output (`shiftmatch open-shifts`)

Long format: one row per (shift, candidate).

`shift_id, patient_id, date, start, end, rank, caregiver_id, score, continuity, acceptance,
no_shows, responsiveness, distance, gender_preference, hours_headroom, distance_km,
visits_together, flags, note`

- `flags` is `;`-separated.
- A shift with no candidates gets one row with empty `rank`/`caregiver_id` and a `note`
  listing its near misses (or `none`).

## Things worth knowing

1. **Called-out visits are still in the schedule file.** All 45 open shifts remain in
   `schedule_week.csv` under the caregiver who called out. `load()` removes them, so the
   freed time doesn't count as a clash or toward weekly hours. If your system of record
   feeds a schedule directly, remove called-out visits the same way.
2. **The ranking doesn't reserve caregivers.** Shifts at the same time can share a top
   candidate, so assigning one caregiver per shift is the scheduler's job. Once a caregiver
   accepts, add the visit to `data.schedule` before ranking the next shift; the clash and
   hours rules then take it into account.
3. **Some shifts have nobody suitable.** On the current data, 35 of 45 open shifts have at least
   one candidate. The other 10 fail on language (Mandarin, Ukrainian), a required male
   caregiver (19 of 140 are male), certificate combinations, or every qualified caregiver
   living more than 25 km away. Treat an empty `candidates` list as "escalate to a human" and
   pass on `near_misses()`.
4. **Hard rules are policy. Weights are judgement calls.** The rules come from the agency
   policy in `data/raw/option2_open_shifts/README.md`. The score weights in
   `config/shift_scoring.yaml` are not fitted: `caregiver_history.csv` only has 90-day
   totals, not individual offers and their outcomes, so there is nothing to validate a
   ranking against yet. Logging each offer and its outcome (accepted, declined, no reply,
   no-show) would allow tuning later.
5. **Distances are straight-line.** The 25 km limit, the travel allowance (30 km/h + 10 min)
   and the distance score use straight-line (haversine) distance, because the data has no
   road network. Real travel is longer.
6. **Overtime candidates need approval before they're contacted.** Candidates flagged
   `needs_overtime_approval` pass the hard rules only because they accept overtime. The
   policy requires a coordinator's sign-off, so don't contact them automatically.
7. **Certificate dates and availability notes are parsed strictly.** Expiry dates come in two
   formats (`2026-12-19` and US `07/24/2027`), and a certificate expiring on the shift day
   still counts as valid. The free-text availability notes follow three templates. A new
   template or an unknown skill spelling makes `load()` raise an error rather than guess, so
   new data fails loudly.
8. **The weekly maximum is per Mon–Sun week**, counting visits already scheduled in the
   week that contains the shift.
9. **The response-time scale tracks urgency.** With `now` set, reply time is measured against
   the time left before the shift (clamped to 30–240 min). For a shift 30 minutes away, a
   35-minute median replier scores 0 on that part.
10. **New acceptance rates are pulled toward the average.** Acceptance is smoothed toward
   the pool average with 10 pseudo-offers, so a caregiver who accepted 1 of 1 offers doesn't
   outrank one who accepted 45 of 50.

## Configuration

`config/shift_scoring.yaml` holds the policy numbers (distance limit, travel speed and
buffer, skills per care need) and the score weights and scales. Unknown keys are rejected.
After changing it, rerun `uv run pytest tests/test_shiftmatch_*.py`. The real-data test
re-checks every candidate against policy and pins the 35/45 coverage, so a policy change
that alters coverage makes that test fail, and you update it on purpose.

## Code map

| File | Role |
|---|---|
| `load.py` | Reads the CSVs as strings, parses every field explicitly into typed records |
| `eligibility.py` | Hard rules; `check()` returns every failure |
| `score.py` | Score parts and the weighted total |
| `rank.py` | `rank_caregivers`, `rank_open_shift`, `Ranking.near_misses` |
| `pipeline.py` | `rank_all`: `shifts` cleaning and eligibility, then shiftmatch ranking |
| `cli.py` | `shiftmatch rank` and `shiftmatch open-shifts` |
| `config.py` | Strict schema for `config/shift_scoring.yaml` |
