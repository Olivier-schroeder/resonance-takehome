"""Cleaning rules, each tested on a toy frame."""

import datetime as dt

import polars as pl
import pytest

from claimcheck.clean import CleanTables, clean, normalise_code, parse_date, payer_id
from tests import toy


def _changes(result: CleanTables, table: str, column: str) -> int:
    return sum(c.rows for c in result.changes if c.table == table and c.column == column)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("PY01", "PY01"),
        ("Northwind Health Plan", "PY01"),
        ("NORTHWIND HP", "PY01"),
        (" harbor medicaid ", "PY02"),
        ("Summit Care Partners", "PY03"),
        ("Acme Health", None),  # unknown -> null, then quarantined
    ],
)
def test_payer_id_maps_every_spelling(raw: str, expected: str | None) -> None:
    out = pl.DataFrame({"payer": [raw]}).select(payer_id("payer"))
    assert out.item() == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-07-09", dt.date(2026, 7, 9)),
        ("07/09/2026", dt.date(2026, 7, 9)),  # US order: July 9, not 7 September
        ("12/29/2026", dt.date(2026, 12, 29)),
        ("29/12/2026", None),  # day-first is not a format we accept
        ("not a date", None),
    ],
)
def test_parse_date_accepts_iso_and_us_only(raw: str, expected: dt.date | None) -> None:
    out = pl.DataFrame({"d": [raw]}).select(parse_date("d"))
    assert out.item() == expected


@pytest.mark.parametrize(("raw", "expected"), [(" U2", "U2"), ("u3 ", "U3"), ("T1019 ", "T1019")])
def test_normalise_code(raw: str, expected: str) -> None:
    assert pl.DataFrame({"c": [raw]}).select(normalise_code("c")).item() == expected


def test_missing_modifier_stays_null() -> None:
    result = clean(toy.raw_tables(claims_history=toy.history({"modifier": None})))
    assert result.claims_history["modifier"].to_list() == [None]


def test_exact_duplicate_rows_dropped_but_duplicate_claims_kept() -> None:
    """An identical exported row is an artefact; a second claim for the same patient, service,
    date and payer is a real (D05) duplicate claim and must stay."""
    same_row = {"claim_id": "C1"}
    same_key_new_claim = {"claim_id": "C2"}
    raw = toy.raw_tables(claims_history=toy.history(same_row, same_row, same_key_new_claim))

    result = clean(raw)

    assert result.claims_history["claim_id"].to_list() == ["C1", "C2"]
    assert _changes(result, "claims_history", "(all columns)") == 1


def test_rows_that_cannot_be_cleaned_are_quarantined_with_a_reason() -> None:
    raw = toy.raw_tables(
        claims_to_check=toy.to_check(
            {"claim_id": "OK"},
            {"claim_id": "BAD_PAYER", "payer": "Acme Health"},
            {"claim_id": "BAD_DATE", "date_of_service": "31/31/2026"},
        )
    )

    result = clean(raw)

    assert result.claims_to_check["claim_id"].to_list() == ["OK"]
    reasons = dict(result.quarantine.select("row_id", "reason").iter_rows())
    assert reasons == {
        "BAD_PAYER": "missing or invalid: payer",
        "BAD_DATE": "missing or invalid: date_of_service",
    }


def test_missing_auth_id_is_kept_not_quarantined() -> None:
    """A missing authorization number is the D07 signal, not a cleaning problem."""
    result = clean(toy.raw_tables(claims_to_check=toy.to_check({"auth_id": None})))
    assert result.claims_to_check.height == 1
    assert result.quarantine.height == 0


def test_changes_count_only_values_that_changed() -> None:
    raw = toy.raw_tables(
        claims_history=toy.history(
            {"claim_id": "C1", "payer": "PY01", "date_of_service": "2026-07-01"},
            {"claim_id": "C2", "payer": "NORTHWIND HP", "date_of_service": "07/01/2026"},
        )
    )

    result = clean(raw)

    assert _changes(result, "claims_history", "payer") == 1
    assert _changes(result, "claims_history", "date_of_service") == 1


def test_evv_visit_past_midnight_belongs_to_clock_in_date() -> None:
    raw = toy.raw_tables(
        evv_visits=toy.visits({"clock_in": "2026-07-01 22:30", "clock_out": "2026-07-02 01:00"})
    )

    evv = clean(raw).evv_visits

    assert evv["service_date"].item() == dt.date(2026, 7, 1)
    assert evv["minutes"].item() == 150


def test_types_are_parsed_explicitly() -> None:
    result = clean(toy.raw_tables())
    schema = result.claims_history.schema
    assert schema["date_of_service"] == pl.Date
    assert schema["units"] == pl.Int64
    assert schema["billed_amount"] == pl.Float64
    assert result.authorizations.schema["units_authorized"] == pl.Int64
