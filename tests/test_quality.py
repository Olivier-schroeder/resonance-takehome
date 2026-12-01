"""Data-quality checks, each triggered on a toy frame."""

from claimcheck.clean import clean
from claimcheck.quality import Finding, errors, run_checks
from tests import toy


def _rows(findings: list[Finding], check: str, table: str | None = None) -> int:
    hits = [f for f in findings if f.check == check and (table is None or f.table == table)]
    assert len(hits) == 1, f"expected exactly one finding named {check!r}"
    return hits[0].rows


def test_valid_toy_data_has_no_errors() -> None:
    findings = run_checks(clean(toy.raw_tables()))
    assert errors(findings) == []


def test_billed_amount_must_equal_units_times_rate() -> None:
    # T1019 is 6.10 per unit: 8 units = 48.80, so 50.00 is off.
    raw = toy.raw_tables(claims_to_check=toy.to_check({"billed_amount": "50.0"}))
    findings = run_checks(clean(raw))
    assert _rows(findings, "billed_amount != units x rate", "claims_to_check") == 1


def test_submitted_before_date_of_service_is_an_error() -> None:
    raw = toy.raw_tables(
        claims_to_check=toy.to_check(
            {"date_of_service": "2026-07-10", "submitted_date": "2026-07-01"}
        )
    )
    failed = errors(run_checks(clean(raw)))
    assert [f.check for f in failed] == ["submitted before date of service"]


def test_paid_claim_with_a_denial_code_is_an_error() -> None:
    raw = toy.raw_tables(claims_history=toy.history({"status": "paid", "denial_code": "D01"}))
    failed = errors(run_checks(clean(raw)))
    assert [f.check for f in failed] == ["status, paid_amount and denial_code disagree"]


def test_amendment_3_remark_with_other_code_is_label_noise() -> None:
    raw = toy.raw_tables(
        claims_history=toy.history(
            {
                "status": "denied",
                "paid_amount": "0",
                "denial_code": "D99",
                "remark": "Contract amendment 3: services must be billed in whole hours",
            }
        )
    )
    findings = run_checks(clean(raw))
    assert _rows(findings, "label noise: 'amendment 3' remark coded other than D10") == 1


DUPLICATE = "new claim repeating an earlier claim (patient, service, date, payer)"


def test_only_the_later_claim_is_a_duplicate_and_corrections_never_are() -> None:
    raw = toy.raw_tables(
        claims_history=toy.history({"patient_id": "PT0999"}),  # unrelated patient
        claims_to_check=toy.to_check(
            {"claim_id": "C1", "submitted_date": "2026-07-05"},  # the original
            {"claim_id": "C2", "submitted_date": "2026-07-06"},  # repeats C1: duplicate
            {
                "claim_id": "C3",
                "submitted_date": "2026-07-07",
                "frequency_code": "7",  # corrected claim: processed in its own right
                "original_claim_id": "C1",
            },
        ),
    )
    findings = run_checks(clean(raw))
    assert _rows(findings, DUPLICATE, "claims_to_check") == 1
    assert _rows(findings, DUPLICATE, "claims_history") == 0


def test_claim_to_check_can_repeat_a_claim_in_the_history() -> None:
    raw = toy.raw_tables(
        claims_history=toy.history({"claim_id": "C_PAST", "submitted_date": "2026-07-05"}),
        claims_to_check=toy.to_check({"claim_id": "C_NEW", "submitted_date": "2026-07-20"}),
    )
    findings = run_checks(clean(raw))
    assert _rows(findings, DUPLICATE, "claims_to_check") == 1
    assert _rows(findings, DUPLICATE, "claims_history") == 0


def test_authorization_mismatch_and_dates_are_flagged() -> None:
    raw = toy.raw_tables(
        claims_to_check=toy.to_check(
            {"claim_id": "OTHER_PATIENT", "patient_id": "PT9999"},
            {
                "claim_id": "OUTSIDE",
                "date_of_service": "2026-09-15",
                "submitted_date": "2026-09-20",
            },
            {"claim_id": "UNKNOWN", "auth_id": "AUTH99999"},
        )
    )
    findings = run_checks(clean(raw))
    table = "claims_to_check"
    assert _rows(findings, "authorization is for another patient, payer or service", table) == 1
    assert _rows(findings, "date of service outside the authorization's dates", table) == 1
    assert _rows(findings, "auth_id not found in authorizations", table) == 1


def test_corrected_claim_must_point_to_a_known_original() -> None:
    raw = toy.raw_tables(
        claims_to_check=toy.to_check(
            {"claim_id": "C1", "frequency_code": "7", "original_claim_id": "C000001"},
            {"claim_id": "C2", "frequency_code": "7", "original_claim_id": "C999999"},
            {"claim_id": "C3", "frequency_code": "7", "original_claim_id": None},
        )
    )
    findings = run_checks(clean(raw))
    assert _rows(findings, "corrected claim whose original is not in the history") == 1
    assert _rows(findings, "corrected claim without original_claim_id") == 1


def test_evv_findings() -> None:
    raw = toy.raw_tables(
        evv_visits=toy.visits(
            {"visit_id": "V1", "clock_in": "2026-07-01 22:00", "clock_out": "2026-07-02 01:00"},
            {"visit_id": "V2", "clock_in": "2026-07-01 08:00", "clock_out": "2026-07-01 09:00"},
            {"visit_id": "V3", "verification_status": "rejected", "patient_id": "PT0002"},
        )
    )
    findings = run_checks(clean(raw))
    assert _rows(findings, "visit runs past midnight") == 1
    assert _rows(findings, "patient-service-days with more than one visit") == 1
    assert _rows(findings, "visit not verified (rejected or manual edit pending)") == 1
