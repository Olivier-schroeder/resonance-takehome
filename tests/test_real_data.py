"""Regression test on the real (synthetic) data pack: the numbers in docs/framing.md hold."""

import pytest

from claimcheck.clean import CleanTables, clean
from claimcheck.ingest import load_raw
from claimcheck.quality import errors, run_checks


@pytest.fixture(scope="module")
def cleaned() -> CleanTables:
    return clean(load_raw())


def _changed(cleaned: CleanTables, table: str, column: str) -> int:
    return sum(c.rows for c in cleaned.changes if c.table == table and c.column == column)


def test_row_counts(cleaned: CleanTables) -> None:
    assert cleaned.claims_history.height == 3830  # 3,862 raw minus 32 exact duplicates
    assert cleaned.claims_to_check.height == 546
    assert cleaned.authorizations.height == 780
    assert cleaned.evv_visits.height == 5076
    assert cleaned.quarantine.height == 0


def test_cleaning_changes_match_the_profile(cleaned: CleanTables) -> None:
    assert _changed(cleaned, "claims_history", "(all columns)") == 32
    assert _changed(cleaned, "claims_history", "payer") == 931  # names instead of IDs
    assert _changed(cleaned, "claims_history", "date_of_service") == 457  # US format
    assert _changed(cleaned, "claims_history", "service_code") == 176  # trailing spaces


def test_no_errors(cleaned: CleanTables) -> None:
    assert errors(run_checks(cleaned)) == []


def test_duplicate_claims(cleaned: CleanTables) -> None:
    """30 repeats in the history (27 were denied D05; 3 presumably for another reason first);
    34 claims to check repeat an earlier claim (26 from the history, 8 within the file)."""
    findings = {
        f.table: f.rows
        for f in run_checks(cleaned)
        if f.check.startswith("new claim repeating an earlier claim")
    }
    assert findings == {"claims_history": 30, "claims_to_check": 34}


def test_only_three_payers_and_known_codes(cleaned: CleanTables) -> None:
    for df in (cleaned.claims_history, cleaned.claims_to_check):
        assert set(df["payer"].unique()) == {"PY01", "PY02", "PY03"}
        assert set(df["service_code"].unique()) == {"T1019", "T1005", "S5125"}
