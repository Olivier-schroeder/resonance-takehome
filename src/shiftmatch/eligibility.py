"""Hard rules from agency policy: a caregiver either may be offered the shift or not.

`check` returns every rule a caregiver fails (not just the first), so a shift with nobody
suitable can show its near-misses, e.g. "only fails: over 25 km".
"""

import datetime as dt
import math
from dataclasses import dataclass

from shiftmatch.config import Policy
from shiftmatch.load import WEEKDAYS, Caregiver, Patient, Visit

EARTH_RADIUS_KM = 6371.0
# The only rules a coordinator might work around (ask outside declared hours, move a visit,
# approve hours, accept a longer trip). Agency, language, gender, skill, cert and blocked
# rules protect the patient or are policy, so failing them is never a "near miss".
NEGOTIABLE_RULES = frozenset({"availability", "schedule", "distance", "hours"})


def distance_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Straight-line (haversine) distance; the data has no road network."""
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(h))


def travel(a: tuple[float, float], b: tuple[float, float], policy: Policy) -> dt.timedelta:
    """Policy travel allowance between two visits: distance at 30 km/h plus 10 minutes."""
    minutes = distance_km(a, b) / policy.travel_speed_kmh * 60 + policy.travel_buffer_minutes
    return dt.timedelta(minutes=minutes)


def hours_in_week(visits: list[Visit], day: dt.date) -> float:
    """Scheduled hours in the Mon-Sun week containing `day`."""
    monday = day - dt.timedelta(days=day.weekday())
    return sum(v.hours for v in visits if monday <= v.start.date() < monday + dt.timedelta(7))


@dataclass(frozen=True)
class Shift:
    """The visit to cover: who, when and where (location defaults to the patient's home)."""

    patient: Patient
    start: dt.datetime
    end: dt.datetime
    location: tuple[float, float]
    exclude: frozenset[str] = frozenset()  # e.g. the caregiver who called out

    @property
    def hours(self) -> float:
        return (self.end - self.start).total_seconds() / 3600


@dataclass(frozen=True)
class Check:
    failures: list[tuple[str, str]]  # (rule, detail), e.g. ("distance", "31.2 km ...")
    needs_overtime_approval: bool
    distance_km: float
    weekly_hours_after: float  # scheduled hours this week, including this shift


def check(
    cg: Caregiver,
    shift: Shift,
    visits: list[Visit],
    patient_homes: dict[str, tuple[float, float]],
    policy: Policy,
) -> Check:
    """Apply every policy rule; `visits` are this caregiver's scheduled visits."""
    p = shift.patient
    fail: list[tuple[str, str]] = []  # (rule, human-readable detail)

    # Who may cover at all
    if cg.agency_id != p.agency_id:
        fail.append(("agency", f"other agency ({cg.agency_id})"))
    if cg.status != "active":
        fail.append(("status", f"status {cg.status}"))
    if cg.caregiver_id in shift.exclude:
        fail.append(("called_out", "called out of this shift"))
    if cg.caregiver_id in p.blocked_caregivers:
        fail.append(("blocked", "blocked by patient"))

    # Skills, certifications, language, gender
    allowed = set(policy.skills_for_care_need[p.care_needs])
    if not cg.skills & allowed:
        fail.append(("skill", f"{p.care_needs} needs {'/'.join(sorted(allowed))}"))
    for cert in sorted(p.required_certifications):
        expiry = cg.certifications.get(cert)
        if expiry is None:
            fail.append(("cert", f"no {cert} cert"))
        elif expiry < shift.start.date():
            fail.append(("cert", f"{cert} cert expired {expiry}"))
    if p.language not in cg.languages:
        fail.append(("language", f"doesn't speak {p.language}"))
    if p.gender_rule == "requires" and cg.gender != p.gender:
        fail.append(("gender", f"patient requires {p.gender}"))

    # Distance from home
    km = distance_km(cg.home, shift.location)
    if km > policy.max_distance_km:
        fail.append(("distance", f"{km:.1f} km from home (max {policy.max_distance_km:g})"))

    # Declared availability
    weekday = WEEKDAYS[shift.start.weekday()]
    window = cg.availability.by_weekday.get(weekday)
    if window is None:
        fail.append(("availability", f"not available {weekday}"))
    elif not (window.start <= shift.start.time() and shift.end.time() <= window.end):
        fail.append(
            ("availability", f"available {weekday} only {window.start:%H:%M}-{window.end:%H:%M}")
        )

    # Clashes with scheduled visits, allowing travel time between them
    for v in visits:
        if v.start < shift.end and shift.start < v.end:
            fail.append(("schedule", f"busy {v.start:%H:%M}-{v.end:%H:%M} ({v.visit_id})"))
            continue
        gap = travel(patient_homes[v.patient_id], shift.location, policy)
        if v.end <= shift.start < v.end + gap:
            fail.append(("schedule", f"can't travel from {v.visit_id} (ends {v.end:%H:%M})"))
        elif shift.end <= v.start < shift.end + gap:
            fail.append(("schedule", f"can't travel to {v.visit_id} (starts {v.start:%H:%M})"))

    # Weekly hours: over the maximum only with overtime consent, then needs approval
    after = hours_in_week(visits, shift.start.date()) + shift.hours
    over = after > cg.max_weekly_hours
    if over and not cg.overtime_ok:
        fail.append(("hours", f"{after:g} h > max {cg.max_weekly_hours:g} h, no overtime"))

    return Check(fail, needs_overtime_approval=over, distance_km=km, weekly_hours_after=after)
