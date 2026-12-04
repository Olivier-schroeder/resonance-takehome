"""Toy records for shiftmatch tests: one valid caregiver and patient; tests override fields.

The toy shift is Mon 30 Nov 2026 07:00-10:30 at the patient's home, and the toy caregiver
passes every rule for it.
"""

import dataclasses
import datetime as dt
from typing import Any

from shiftmatch.eligibility import EARTH_RADIUS_KM, Check, Shift, check
from shiftmatch.load import WEEKDAYS, Availability, Caregiver, Data, Patient, Visit, Window

HOME = (40.0, -75.0)
KM_PER_DEG_LAT = 2 * 3.141592653589793 * EARTH_RADIUS_KM / 360
MON = dt.date(2026, 11, 30)

CAREGIVER = Caregiver(
    caregiver_id="C1",
    name="Toy Carer",
    agency_id="A01",
    status="active",
    gender="F",
    languages=frozenset({"English"}),
    skills=frozenset({"HHA"}),
    certifications={},
    home=HOME,
    has_car=True,
    max_weekly_hours=40,
    overtime_ok=False,
    availability=Availability({d: Window(dt.time(6), dt.time(22)) for d in WEEKDAYS}, "form"),
    offers_90d=20,
    accepted_90d=14,
    no_shows_90d=0,
    median_response_minutes=10,
)
PATIENT = Patient(
    patient_id="P1",
    agency_id="A01",
    home=HOME,
    language="English",
    care_needs="HHA",
    required_certifications=frozenset(),
    gender_rule="none",
    gender=None,
    blocked_caregivers=frozenset(),
)


def caregiver(**changes: Any) -> Caregiver:
    return dataclasses.replace(CAREGIVER, **changes)


def patient(**changes: Any) -> Patient:
    return dataclasses.replace(PATIENT, **changes)


def north(km: float) -> tuple[float, float]:
    """A point `km` due north of HOME."""
    return (HOME[0] + km / KM_PER_DEG_LAT, HOME[1])


def at(clock: str, day: dt.date = MON) -> dt.datetime:
    return dt.datetime.combine(day, dt.time.fromisoformat(clock))


def visit(start: str, end: str, patient_id: str = "P2", day: dt.date = MON) -> Visit:
    return Visit(f"V{start}", "C1", patient_id, at(start, day), at(end, day))


def shift(p: Patient = PATIENT, start: str = "07:00", end: str = "10:30", **kw: Any) -> Shift:
    return Shift(p, at(start), at(end), kw.pop("location", p.home), **kw)


def run_check(
    cg: Caregiver = CAREGIVER,
    s: Shift | None = None,
    visits: list[Visit] | None = None,
    homes: dict[str, tuple[float, float]] | None = None,
) -> Check:
    from shiftmatch.config import load_settings

    return check(cg, s or shift(), visits or [], homes or {"P2": HOME}, load_settings().policy)


def rules(chk: Check) -> list[str]:
    return [rule for rule, _ in chk.failures]


def data(caregivers: list[Caregiver], patients: list[Patient], **kw: Any) -> Data:
    return Data(
        caregivers={c.caregiver_id: c for c in caregivers},
        patients={p.patient_id: p for p in patients},
        schedule=kw.get("schedule", []),
        open_shifts=[],
        visit_counts=kw.get("visit_counts", {}),
    )
