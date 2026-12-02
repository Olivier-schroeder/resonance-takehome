"""The engine: priority between failures, running totals in submission order, no leakage."""

import datetime as dt

from claimcheck.engine import Verdict, run
from claimcheck.rules import load_rules
from tests.toy import claim, stream

RULES = load_rules()


def _by_id(verdicts: list[Verdict]) -> dict[str, Verdict]:
    return {v.claim.claim_id: v for v in verdicts}


def test_reports_all_failures_and_predicts_the_payers_top_priority() -> None:
    # Northwind: late (D03) and too many units (D09) -> payer reports D09.
    late_and_long = claim(units=10, submitted_date=dt.date(2026, 9, 1))
    [verdict] = run(stream(late_and_long), RULES)
    assert verdict.status == "denied"
    assert verdict.denial_code == "D09"
    assert [f.code for f in verdict.failures] == ["D09", "D03"]


def test_summit_reports_authorization_before_units() -> None:
    c = claim(payer="PY03", units=12, auth_id=None)  # D07 and D09
    [verdict] = run(stream(c), RULES)
    assert verdict.denial_code == "D07"


def test_paid_claims_use_up_authorization_units_in_submission_order() -> None:
    first = claim(claim_id="A", units=8, units_authorized=12)
    second = claim(
        claim_id="B",
        units=8,
        units_authorized=12,
        date_of_service=dt.date(2026, 7, 16),
        submitted_date=dt.date(2026, 7, 21),
    )
    verdicts = _by_id(run(stream(first, second), RULES))
    assert verdicts["A"].status == "paid"
    assert verdicts["B"].denial_code == "D02"


def test_a_denied_claim_uses_no_units() -> None:
    denied = claim(claim_id="A", units=8, units_authorized=12, verified_minutes=None)  # D01
    later = claim(
        claim_id="B",
        units=8,
        units_authorized=12,
        date_of_service=dt.date(2026, 7, 16),
        submitted_date=dt.date(2026, 7, 21),
    )
    verdicts = _by_id(run(stream(denied, later), RULES))
    assert verdicts["A"].denial_code == "D01"
    assert verdicts["B"].status == "paid"


def test_past_claims_use_their_actual_outcome_for_the_totals() -> None:
    """The engine predicts the past claim paid, but the payer denied it (a reason we cannot
    see): it must not use units for the claims after it."""
    past = claim(claim_id="A", source="history", actual_status="denied", actual_code="D99")
    later = claim(
        claim_id="B",
        units_authorized=8,  # only enough if A used none
        date_of_service=dt.date(2026, 7, 16),  # another day: not a duplicate of A
        submitted_date=dt.date(2026, 7, 21),
    )
    verdicts = _by_id(run(stream(past, later), RULES))
    assert verdicts["A"].status == "paid"  # what the rules say
    assert verdicts["B"].status == "paid"  # A did not use the 8 units


def test_a_claims_own_outcome_never_changes_its_verdict() -> None:
    """Leakage guard: flipping a past claim's own label leaves its verdict unchanged."""
    for label in ("paid", "denied"):
        c = claim(source="history", actual_status=label, units=10)  # breaks D09
        [verdict] = run(stream(c), RULES)
        assert verdict.denial_code == "D09"


def test_second_claim_for_the_same_visit_is_a_duplicate() -> None:
    original = claim(claim_id="A")
    repeat = claim(claim_id="B", submitted_date=dt.date(2026, 7, 21))
    verdicts = _by_id(run(stream(original, repeat), RULES))
    assert verdicts["A"].status == "paid"
    assert verdicts["B"].denial_code == "D05"


def test_corrected_claim_is_not_a_duplicate_but_goes_to_review() -> None:
    original = claim(claim_id="A", auth_id=None)  # denied D07
    corrected = claim(
        claim_id="B",
        frequency_code="7",
        original_claim_id="A",
        submitted_date=dt.date(2026, 7, 21),
    )
    verdicts = _by_id(run(stream(original, corrected), RULES))
    assert verdicts["B"].status == "paid"
    assert verdicts["B"].needs_review


def test_undocumented_rule_goes_to_review() -> None:
    [verdict] = run(stream(claim(payer="PY03", units=7)), RULES)
    assert verdict.denial_code == "D10"
    assert verdict.needs_review
    assert verdict.review_reason is not None
    assert "undocumented" in verdict.review_reason


def test_conflicting_unit_limits_get_one_fix() -> None:
    """Regression (claim C021703): verified time allowed 35 units, Harbor's daily maximum 32;
    the two fixes used to disagree."""
    c = claim(payer="PY02", modifier="U2", units=36, verified_minutes=530)  # U2: Harbor's T1019
    [verdict] = run(stream(c), RULES)
    fixes = {f.code: f.fix for f in verdict.failures}
    assert set(fixes) == {"D09", "D06"}
    assert all("32 units" in fix for fix in fixes.values())
