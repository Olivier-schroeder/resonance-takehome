"""Toy data frames for tests (lecture 2: small frames that cover the edge cases).

Each builder starts from one valid raw row (all text, as `ingest` reads it); a test overrides
only the fields it is about.
"""

import dataclasses
import datetime as dt
from collections.abc import Mapping

import polars as pl

from claimcheck.checks import Claim
from claimcheck.ingest import RawTables

CLAIM: dict[str, str | None] = {
    "claim_id": "C000001",
    "agency_id": "AG001",
    "payer": "PY01",
    "patient_id": "PT0001",
    "service_code": "T1019",
    "date_of_service": "2026-07-01",
    "submitted_date": "2026-07-05",
    "units": "8",
    "auth_id": "AUTH00001",
    "modifier": None,
    "frequency_code": "1",
    "original_claim_id": None,
    "billed_amount": "48.8",
}
LABELS: dict[str, str | None] = {
    "status": "paid",
    "paid_amount": "48.8",
    "denial_code": None,
    "remark": None,
}
AUTH: dict[str, str | None] = {
    "auth_id": "AUTH00001",
    "patient_id": "PT0001",
    "payer_id": "PY01",
    "service_code": "T1019",
    "start_date": "2026-06-01",
    "end_date": "2026-08-31",
    "units_authorized": "200",
}
VISIT: dict[str, str | None] = {
    "visit_id": "V000001",
    "caregiver_id": "CG0001",
    "patient_id": "PT0001",
    "service_code": "T1019",
    "clock_in": "2026-07-01 09:00",
    "clock_out": "2026-07-01 11:00",
    "verification_status": "verified",
}


def _frame(base: dict[str, str | None], rows: list[Mapping[str, str | None]]) -> pl.DataFrame:
    rows = rows or [{}]
    return pl.DataFrame([base | dict(row) for row in rows], schema=dict.fromkeys(base, pl.String))


def history(*rows: Mapping[str, str | None]) -> pl.DataFrame:
    return _frame(CLAIM | LABELS, list(rows))


def to_check(*rows: Mapping[str, str | None]) -> pl.DataFrame:
    return _frame(CLAIM, list(rows))


def auths(*rows: Mapping[str, str | None]) -> pl.DataFrame:
    return _frame(AUTH, list(rows))


def visits(*rows: Mapping[str, str | None]) -> pl.DataFrame:
    return _frame(VISIT, list(rows))


def raw_tables(
    claims_history: pl.DataFrame | None = None,
    claims_to_check: pl.DataFrame | None = None,
    authorizations: pl.DataFrame | None = None,
    evv_visits: pl.DataFrame | None = None,
) -> RawTables:
    return RawTables(
        claims_history=history() if claims_history is None else claims_history,
        claims_to_check=to_check() if claims_to_check is None else claims_to_check,
        authorizations=auths() if authorizations is None else authorizations,
        evv_visits=visits() if evv_visits is None else evv_visits,
    )


# --- Toy claims for the checks and the engine -----------------------------------------------

CLAIM_DEFAULTS: dict[str, object] = {
    "claim_id": "C1",
    "source": "to_check",
    "agency_id": "AG001",
    "payer": "PY01",
    "patient_id": "PT0001",
    "service_code": "T1019",
    "date_of_service": dt.date(2026, 7, 15),  # a Wednesday
    "submitted_date": dt.date(2026, 7, 20),
    "units": 8,
    "auth_id": "AUTH1",
    "modifier": None,
    "frequency_code": "1",
    "original_claim_id": None,
    "billed_amount": 48.8,
    "actual_status": None,
    "actual_code": None,
    "verified_minutes": 120,
    "visit_statuses": ["verified"],
    "auth_patient_id": "PT0001",
    "auth_payer": "PY01",
    "auth_service_code": "T1019",
    "auth_start": dt.date(2026, 6, 1),
    "auth_end": dt.date(2026, 8, 31),
    "units_authorized": 200,
    "covering_auth_id": "AUTH1",
}


def claim(**overrides: object) -> Claim:
    """A valid Northwind claim that passes every check; override what the test is about."""
    fields = CLAIM_DEFAULTS | overrides
    if "payer" in overrides and "auth_payer" not in overrides:
        fields["auth_payer"] = overrides["payer"]  # keep the authorization consistent
    return Claim(**fields)  # type: ignore[arg-type]


def stream(*claims: Claim) -> pl.DataFrame:
    """A claim stream (as `prepare.claim_stream` returns) from toy claims, in the given order."""
    return pl.DataFrame([dataclasses.asdict(c) for c in claims], infer_schema_length=None)
