"""Score parts and ranking order on toy data."""

import datetime as dt

import pytest

from shiftmatch.config import load_settings
from shiftmatch.rank import rank_caregivers
from shiftmatch.score import acceptance, continuity, no_shows, responsiveness, total
from tests.shift_toy import CAREGIVER, at, caregiver, data, north, patient, shift

SCORING = load_settings().scoring


def test_continuity_log_scale() -> None:
    assert continuity(0, 52) == 0
    assert continuity(52, 52) == 1
    assert continuity(500, 52) == 1
    assert continuity(5, 52) > 0.4  # the first few visits count for a lot


def test_acceptance_is_smoothed_toward_pool() -> None:
    one_of_one = caregiver(offers_90d=1, accepted_90d=1)
    assert acceptance(one_of_one, pool_rate=0.7, prior_strength=10) == pytest.approx(8 / 11)
    busy = caregiver(offers_90d=100, accepted_90d=90)
    assert acceptance(busy, 0.7, 10) > acceptance(one_of_one, 0.7, 10)
    assert acceptance(caregiver(offers_90d=0, accepted_90d=0), 0.7, 10) == pytest.approx(0.7)


def test_no_shows() -> None:
    assert no_shows(caregiver(no_shows_90d=0), 0.2) == 1
    assert no_shows(caregiver(accepted_90d=10, no_shows_90d=1), 0.2) == pytest.approx(0.5)
    assert no_shows(caregiver(accepted_90d=10, no_shows_90d=5), 0.2) == 0


def test_responsiveness_depends_on_urgency() -> None:
    slow = caregiver(median_response_minutes=35)
    s = shift()
    relaxed = responsiveness(slow, s, now=None, cfg=SCORING)  # scale 240 min
    urgent = responsiveness(slow, s, now=at("06:30"), cfg=SCORING)  # 30 min to go
    assert relaxed > 0.8
    assert urgent == 0


def test_total_is_0_to_100() -> None:
    parts = dict.fromkeys(SCORING.weights.model_dump(), 1.0)
    assert total(parts, SCORING) == pytest.approx(100)
    assert total(dict.fromkeys(parts, 0.0), SCORING) == 0


def test_familiar_caregiver_ranks_first() -> None:
    stranger = caregiver(caregiver_id="C2")
    d = data([CAREGIVER, stranger], [patient()], visit_counts={("C1", "P1"): 30})
    ranking = rank_caregivers(d, "P1", at("07:00"), at("10:30"))
    assert [c.caregiver_id for c in ranking.candidates] == ["C1", "C2"]
    assert ranking.candidates[0].visits_together == 30


def test_preferred_gender_ranks_higher_but_other_still_offered() -> None:
    man = caregiver(caregiver_id="C2", gender="M")
    d = data([CAREGIVER, man], [patient(gender_rule="prefers", gender="F")])
    ranking = rank_caregivers(d, "P1", at("07:00"), at("10:30"))
    assert [c.caregiver_id for c in ranking.candidates] == ["C1", "C2"]


def test_closer_caregiver_ranks_higher() -> None:
    far = caregiver(caregiver_id="C2", home=north(20))
    d = data([far, CAREGIVER], [patient()])
    assert rank_caregivers(d, "P1", at("07:00"), at("10:30")).candidates[0].caregiver_id == "C1"


def test_location_override_changes_distance() -> None:
    d = data([CAREGIVER], [patient()])
    ranking = rank_caregivers(d, "P1", at("07:00"), at("10:30"), location=north(30))
    assert ranking.candidates == []
    assert ranking.excluded[0].rules == ["distance"]


def test_overtime_flag_and_near_misses() -> None:
    ot = caregiver(max_weekly_hours=3, overtime_ok=True, availability=CAREGIVER.availability)
    d = data([ot], [patient()])
    ranking = rank_caregivers(d, "P1", at("07:00"), at("10:30"))
    assert ranking.candidates[0].flags == ["needs_overtime_approval"]

    other_agency = caregiver(caregiver_id="C2", agency_id="A02")
    too_far = caregiver(caregiver_id="C3", home=north(30))
    no_english = caregiver(caregiver_id="C4", languages=frozenset({"Spanish"}))
    d = data([other_agency, too_far, no_english], [patient()])
    ranking = rank_caregivers(d, "P1", at("07:00"), at("10:30"))
    # Agency and language are never negotiable; 30 km is something a coordinator can weigh.
    assert [e.caregiver_id for e in ranking.near_misses()] == ["C3"]


def test_ties_broken_by_id() -> None:
    twins = [caregiver(caregiver_id=i) for i in ("C9", "C2", "C5")]
    d = data(twins, [patient()])
    ranking = rank_caregivers(d, "P1", dt.datetime(2026, 11, 30, 7), dt.datetime(2026, 11, 30, 10))
    assert [c.caregiver_id for c in ranking.candidates] == ["C2", "C5", "C9"]


def test_upstream_eligibility_decides_and_disagreements_are_reported() -> None:
    ok = caregiver(caregiver_id="C2")
    too_far = caregiver(caregiver_id="C3", home=north(30))
    d = data([ok, too_far], [patient()])
    # Upstream allows C3 (shiftmatch says too far) and drops C2 (shiftmatch says fine).
    ranking = rank_caregivers(d, "P1", at("07:00"), at("10:30"), allowed=frozenset({"C3"}))
    assert [c.caregiver_id for c in ranking.candidates] == ["C3"]
    assert [e.rules for e in ranking.excluded] == [["upstream"]]
    assert ranking.disagreements == ["C2", "C3"]
    # Agreeing upstream list: no disagreements.
    agree = rank_caregivers(d, "P1", at("07:00"), at("10:30"), allowed=frozenset({"C2"}))
    assert agree.disagreements == []
