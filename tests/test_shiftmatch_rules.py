"""Hard rules, one edge case at a time (toy caregiver passes everything unless changed)."""

import datetime as dt

import pytest

from shiftmatch.load import Availability, Window
from tests.shift_toy import (
    MON,
    caregiver,
    north,
    patient,
    rules,
    run_check,
    shift,
    visit,
)


def test_toy_caregiver_passes() -> None:
    assert run_check().failures == []


@pytest.mark.parametrize(
    ("changes", "rule"),
    [
        ({"agency_id": "A02"}, "agency"),
        ({"status": "on leave"}, "status"),
        ({"languages": frozenset({"Spanish"})}, "language"),
        ({"skills": frozenset({"PCA"})}, "skill"),  # HHA patient needs HHA or CNA
    ],
)
def test_caregiver_field_rules(changes: dict[str, object], rule: str) -> None:
    assert rules(run_check(caregiver(**changes))) == [rule]


def test_cna_covers_hha_and_any_skill_covers_pca() -> None:
    assert run_check(caregiver(skills=frozenset({"CNA"}))).failures == []
    pca = shift(patient(care_needs="PCA"))
    for skill in ("PCA", "HHA", "CNA"):
        assert run_check(caregiver(skills=frozenset({skill})), pca).failures == []


def test_called_out_and_blocked() -> None:
    assert rules(run_check(s=shift(exclude=frozenset({"C1"})))) == ["called_out"]
    assert rules(run_check(s=shift(patient(blocked_caregivers=frozenset({"C1"}))))) == ["blocked"]


def test_cert_valid_on_shift_day_but_not_after() -> None:
    needs = shift(patient(required_certifications=frozenset({"Hoyer lift"})))
    assert rules(run_check(s=needs)) == ["cert"]  # none held
    on_day = caregiver(certifications={"Hoyer lift": MON})
    assert run_check(on_day, needs).failures == []
    day_before = caregiver(certifications={"Hoyer lift": MON - dt.timedelta(days=1)})
    assert rules(run_check(day_before, needs)) == ["cert"]


def test_gender_requires_is_hard_prefers_is_not() -> None:
    assert rules(run_check(s=shift(patient(gender_rule="requires", gender="M")))) == ["gender"]
    assert run_check(s=shift(patient(gender_rule="prefers", gender="M"))).failures == []


def test_distance_limit() -> None:
    assert run_check(s=shift(location=north(24.9))).failures == []
    assert rules(run_check(s=shift(location=north(25.1)))) == ["distance"]


def test_availability_window_and_day() -> None:
    weekdays_only = Availability({"Tue": Window(dt.time(6), dt.time(22))}, "notes")
    assert rules(run_check(caregiver(availability=weekdays_only))) == ["availability"]
    late = Availability({"Mon": Window(dt.time(8), dt.time(16))}, "form")
    assert rules(run_check(caregiver(availability=late))) == ["availability"]
    exact = Availability({"Mon": Window(dt.time(7), dt.time(10, 30))}, "form")
    assert run_check(caregiver(availability=exact)).failures == []


def test_overlapping_visit() -> None:
    assert rules(run_check(visits=[visit("09:00", "12:00")])) == ["schedule"]


def test_travel_time_between_visits() -> None:
    # Previous visit 6 km away: 6 km at 30 km/h = 12 min, plus 10 min = 22 min needed.
    homes = {"P2": north(6)}
    assert rules(run_check(visits=[visit("05:00", "06:40")], homes=homes)) == ["schedule"]
    assert run_check(visits=[visit("05:00", "06:38")], homes=homes).failures == []
    # And after the shift (ends 10:30): next visit must start at 10:52 or later.
    assert rules(run_check(visits=[visit("10:45", "12:00")], homes=homes)) == ["schedule"]
    assert run_check(visits=[visit("10:52", "12:00")], homes=homes).failures == []


def test_visits_on_other_days_dont_clash() -> None:
    assert run_check(visits=[visit("07:00", "10:30", day=MON + dt.timedelta(1))]).failures == []


def test_weekly_hours_and_overtime() -> None:
    # Max 20 h; 17 h already this week + 3.5 h shift = 20.5 h.
    week = [visit("07:00", "15:30", day=MON + dt.timedelta(d)) for d in (1, 2)]  # 2 x 8.5 h
    capped = caregiver(max_weekly_hours=20)
    assert rules(run_check(capped, visits=week)) == ["hours"]
    chk = run_check(caregiver(max_weekly_hours=20, overtime_ok=True), visits=week)
    assert chk.failures == []
    assert chk.needs_overtime_approval
    assert not run_check(caregiver(max_weekly_hours=20.5), visits=week).needs_overtime_approval


def test_last_weeks_visits_dont_count_toward_hours() -> None:
    last_week = [visit("07:00", "19:00", day=MON - dt.timedelta(d)) for d in (1, 2, 3)]
    assert run_check(caregiver(max_weekly_hours=10), visits=last_week).failures == []


def test_all_failures_reported() -> None:
    far_and_foreign = caregiver(languages=frozenset({"Spanish"}), home=north(40))
    assert rules(run_check(far_and_foreign)) == ["language", "distance"]
