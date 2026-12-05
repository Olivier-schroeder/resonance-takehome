"""Open shifts end to end: `shifts` cleans and filters, `shiftmatch` scores and ranks.

    shifts.clean -> shifts.eligibility (who may cover) -> shiftmatch (score, rank, explain)

Used by the web app and `shiftmatch open-shifts`.
"""

from collections import defaultdict
from pathlib import Path

from shiftmatch.load import Data, OpenShift, load
from shiftmatch.rank import Ranking, rank_open_shift
from shifts.clean import clean, read_raw
from shifts.eligibility import eligible

SHIFTS_RAW_DIR = Path(__file__).resolve().parents[2] / "option2_open_shifts"
# The clean tables shifts.eligibility needs (same list as `shifts.eligibility.main`).
ELIGIBILITY_TABLES = [
    "open_shifts",
    "caregivers",
    "patients",
    "caregiver_certifications",
    "availability",
    "schedule_week",
    "patient_caregiver_history",
]


def eligible_by_shift(raw_dir: Path = SHIFTS_RAW_DIR) -> dict[str, frozenset[str]]:
    """shift_id -> caregivers the eligibility step allows (shifts with nobody are absent)."""
    tables = clean(read_raw(raw_dir))
    pairs = eligible({name: getattr(tables, name) for name in ELIGIBILITY_TABLES})
    allowed: dict[str, set[str]] = defaultdict(set)
    for shift_id, caregiver_id in pairs.select("shift_id", "caregiver_id").iter_rows():
        allowed[shift_id].add(caregiver_id)
    return {sid: frozenset(ids) for sid, ids in allowed.items()}


def rank_all(data: Data | None = None) -> list[tuple[OpenShift, Ranking]]:
    """Every open shift with its ranking, in the order of `open_shifts.csv`."""
    data = data or load()
    allowed = eligible_by_shift()
    return [
        (s, rank_open_shift(data, s, allowed=allowed.get(s.shift_id, frozenset())))
        for s in data.open_shifts
    ]
