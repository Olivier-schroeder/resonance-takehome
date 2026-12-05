"""The 45 real open shifts: every ranked candidate re-checked against policy independently.

These checks deliberately don't reuse `eligibility.check`: they restate the README's policy
in the simplest way, so a bug in the rule code can't hide behind itself.
"""

from functools import cache

import pytest

from shiftmatch.eligibility import distance_km
from shiftmatch.load import Data, load
from shiftmatch.rank import Ranking, rank_open_shift


@cache
def real() -> tuple[Data, dict[str, Ranking]]:
    d = load()
    return d, {s.shift_id: rank_open_shift(d, s) for s in d.open_shifts}


def test_every_candidate_meets_policy() -> None:
    d, rankings = real()
    for s in d.open_shifts:
        p = d.patients[s.patient_id]
        for c in rankings[s.shift_id].candidates:
            cg = d.caregivers[c.caregiver_id]
            where = f"{s.shift_id} {cg.caregiver_id}"
            assert cg.agency_id == p.agency_id, where
            assert cg.status == "active", where
            assert cg.caregiver_id != s.original_caregiver_id, where
            assert cg.caregiver_id not in p.blocked_caregivers, where
            assert p.language in cg.languages, where
            if p.care_needs == "HHA":
                assert cg.skills & {"HHA", "CNA"}, where
            for cert in p.required_certifications:
                assert cg.certifications[cert] >= s.start.date(), where
            if p.gender_rule == "requires":
                assert cg.gender == p.gender, where
            assert distance_km(cg.home, p.home) <= 25, where
            for v in d.schedule:  # no overlap (travel time is covered by the toy tests)
                if v.caregiver_id == cg.caregiver_id:
                    assert not (v.start < s.end and s.start < v.end), where


def test_coverage_and_unfilled_reasons() -> None:
    """Regression pin: 35 of 45 shifts have candidates (see DECISIONS.md for the 10 without)."""
    _, rankings = real()
    unfilled = [sid for sid, r in rankings.items() if not r.candidates]
    assert len(unfilled) == 10


def test_scores_are_sorted_and_in_range() -> None:
    _, rankings = real()
    for r in rankings.values():
        scores = [c.score for c in r.candidates]
        assert scores == sorted(scores, reverse=True)
        assert all(0 <= x <= 100 for x in scores)


def test_deterministic() -> None:
    d, rankings = real()
    s = d.open_shifts[0]
    assert rank_open_shift(d, s) == rankings[s.shift_id]


@pytest.mark.parametrize("language", ["Mandarin", "Ukrainian"])
def test_rare_languages_only_get_speakers(language: str) -> None:
    d, rankings = real()
    for s in d.open_shifts:
        if d.patients[s.patient_id].language == language:
            for c in rankings[s.shift_id].candidates:
                assert language in d.caregivers[c.caregiver_id].languages


def test_pipeline_rules_agree_and_match_shiftmatch_alone() -> None:
    """shifts.eligibility (the pipeline's filter) and shiftmatch's rules pick the same people."""
    from shiftmatch.pipeline import rank_all

    d, alone = real()
    for s, r in rank_all(d):
        assert r.disagreements == [], s.shift_id
        assert r.candidates == alone[s.shift_id].candidates, s.shift_id
