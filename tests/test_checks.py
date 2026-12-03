"""One test group per denial code: a claim that passes and one that fails."""

import datetime as dt

from claimcheck import checks
from claimcheck.rules import load_rules
from tests.toy import claim

RULES = load_rules()
NORTHWIND, HARBOR, SUMMIT = RULES.payers["PY01"], RULES.payers["PY02"], RULES.payers["PY03"]


def test_valid_claim_passes_every_check() -> None:
    c = claim()
    assert [check(c, NORTHWIND) for check in checks.CLAIM_CHECKS] == [None] * 7


def test_d01_no_verified_visit() -> None:
    failure = checks.no_verified_visit(
        claim(verified_minutes=None, visit_statuses=["rejected"]), NORTHWIND
    )
    assert failure is not None
    assert failure.code == "D01"
    assert "rejected" in failure.reason


def test_d09_northwind_eight_minute_rule_boundary() -> None:
    # 128 minutes = 8 full units + 8 minutes -> 9 units allowed; 127 minutes -> 8.
    assert (
        checks.units_exceed_verified_time(claim(units=9, verified_minutes=128), NORTHWIND) is None
    )
    failure = checks.units_exceed_verified_time(claim(units=9, verified_minutes=127), NORTHWIND)
    assert failure is not None
    assert failure.fix == "Reduce to 8 units."


def test_d09_harbor_bills_complete_units_only() -> None:
    c = claim(payer="PY02", units=9, verified_minutes=128)
    assert checks.units_exceed_verified_time(c, HARBOR) is not None


def test_d03_northwind_limit_depends_on_date_of_service() -> None:
    july = claim(date_of_service=dt.date(2026, 7, 15), submitted_date=dt.date(2026, 8, 15))
    august = claim(date_of_service=dt.date(2026, 8, 15), submitted_date=dt.date(2026, 9, 15))
    assert checks.filed_too_late(july, NORTHWIND) is not None  # 31 days > 30
    assert checks.filed_too_late(august, NORTHWIND) is None  # 31 days <= 45 (bulletin)


def test_d03_harbor_has_no_filing_limit() -> None:
    late = claim(payer="PY02", submitted_date=dt.date(2027, 1, 31))
    assert checks.filed_too_late(late, HARBOR) is None


def test_d04_harbor_weekend_modifier() -> None:
    saturday = dt.date(2026, 9, 5)
    wrong = claim(payer="PY02", date_of_service=saturday, modifier="U2")
    right = claim(payer="PY02", date_of_service=saturday, modifier="U3")
    failure = checks.wrong_modifier(wrong, HARBOR)
    assert failure is not None
    assert failure.fix == "Change the modifier to U3."
    assert checks.wrong_modifier(right, HARBOR) is None


def test_d07_missing_authorization_suggests_one_that_covers_the_date() -> None:
    failure = checks.authorization_missing(claim(auth_id=None, covering_auth_id="AUTH9"), NORTHWIND)
    assert failure is not None
    assert "AUTH9" in failure.fix


def test_d08_authorization_outside_its_dates() -> None:
    c = claim(date_of_service=dt.date(2026, 9, 2), covering_auth_id="AUTH2")
    failure = checks.authorization_invalid(c, NORTHWIND)
    assert failure is not None
    assert "covers 2026-06-01 to 2026-08-31" in failure.reason
    assert "AUTH2" in failure.fix


def test_d08_authorization_for_another_patient() -> None:
    failure = checks.authorization_invalid(claim(auth_patient_id="PT0002"), NORTHWIND)
    assert failure is not None
    assert "another patient" in failure.reason


def test_d10_summit_whole_hours_from_july() -> None:
    june = claim(payer="PY03", date_of_service=dt.date(2026, 6, 30), units=7)
    july = claim(payer="PY03", date_of_service=dt.date(2026, 7, 1), units=7)
    assert checks.not_whole_hours(june, SUMMIT) is None
    assert checks.not_whole_hours(july, SUMMIT) is not None
    assert checks.not_whole_hours(claim(payer="PY03", units=8), SUMMIT) is None


def test_fixes_do_not_conflict() -> None:
    """293 verified minutes support 19 units, but Summit needs whole hours: suggest 16."""
    c = claim(payer="PY03", units=20, verified_minutes=293)
    failure = checks.units_exceed_verified_time(c, SUMMIT)
    assert failure is not None
    assert failure.fix == "Reduce to 16 units."


def test_d05_duplicate_but_never_a_corrected_claim() -> None:
    assert checks.duplicate_claim(claim(), NORTHWIND, earlier="C0") is not None
    corrected = claim(frequency_code="7", original_claim_id="C0")
    assert checks.duplicate_claim(corrected, NORTHWIND, earlier="C0") is None
    assert checks.duplicate_claim(claim(), NORTHWIND, earlier=None) is None


def test_d02_authorization_units_left() -> None:
    c = claim(units=8, units_authorized=20)
    assert checks.authorization_exhausted(c, NORTHWIND, used=12) is None  # exactly fits
    assert checks.authorization_exhausted(c, NORTHWIND, used=13) is not None


def test_d06_harbor_daily_maximum() -> None:
    c = claim(payer="PY02", units=8)
    assert checks.daily_max_exceeded(c, HARBOR, paid_today=24) is None  # 32 exactly
    failure = checks.daily_max_exceeded(c, HARBOR, paid_today=25)
    assert failure is not None
    assert failure.fix == "Bill at most 7 units for this date."
    alone = checks.daily_max_exceeded(claim(payer="PY02", units=36), HARBOR, paid_today=0)
    assert alone is not None
    assert alone.reason == "Bills 36 units in one day; the daily maximum is 32."
    assert checks.daily_max_exceeded(claim(), NORTHWIND, paid_today=99) is None  # no cap


# --- One consistent unit figure across unit rules -------------------------------------------


def test_recommended_units_takes_the_tightest_unit_limit() -> None:
    # Harbor, 36 billed: verified time allows 35 (530 min), the daily maximum 32.
    c = claim(payer="PY02", units=36, verified_minutes=530)
    assert checks.recommended_units(c, HARBOR, auth_used=0, paid_today=0) == 32
    assert checks.recommended_units(c, HARBOR, auth_used=190, paid_today=0) == 10  # auth: 200


def test_recommended_units_respects_whole_hours() -> None:
    c = claim(payer="PY03", units=12, verified_minutes=600, units_authorized=20)
    assert checks.recommended_units(c, SUMMIT, auth_used=13, paid_today=0) == 4  # 7 -> 4


def test_an_invalid_authorization_does_not_cap_the_units() -> None:
    """The biller will switch to a valid authorization, so the wrong one's balance is moot."""
    c = claim(units=8, units_authorized=2, date_of_service=dt.date(2026, 9, 2))  # outside dates
    assert checks.recommended_units(c, NORTHWIND, auth_used=0, paid_today=0) == 8


def test_unit_fixes_all_name_the_same_number() -> None:
    failures = [
        checks.Failure("D09", "r", "Reduce to 35 units.", "s"),
        checks.Failure("D06", "r", "Bill at most 32 units for this date.", "s"),
        checks.Failure("D07", "r", "Add an authorization.", "s"),
    ]
    fixed = checks.with_consistent_unit_fixes(failures, 32)
    assert "32 units" in fixed[0].fix
    assert "32 units" in fixed[1].fix
    assert fixed[2].fix == "Add an authorization."  # not a unit rule: unchanged
