"""Regression test on the real (synthetic) data pack: the numbers in docs/framing.md hold."""

from pathlib import Path

import polars as pl
import pytest
from typer.testing import CliRunner

from claimcheck.clean import CleanTables, clean
from claimcheck.cli import app
from claimcheck.engine import Verdict, run
from claimcheck.ingest import load_raw
from claimcheck.precedence import learn_priority
from claimcheck.prepare import claim_stream
from claimcheck.quality import errors, run_checks
from claimcheck.rules import load_rules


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


# --- The engine on the real data (in-sample: honest numbers come from walk-forward, step 3) --


@pytest.fixture(scope="module")
def verdicts(cleaned: CleanTables) -> list[Verdict]:
    return run(claim_stream(cleaned), load_rules())


def test_stream_has_every_claim_once(cleaned: CleanTables) -> None:
    stream = claim_stream(cleaned)
    assert stream.height == 3830 + 546
    assert stream["claim_id"].n_unique() == stream.height


def test_history_replay_accuracy(verdicts: list[Verdict]) -> None:
    """Regression guard. Known misses: 61 unpredictable D99 denials, 12 amendment-3 denials
    labelled D99, 1 D03/D05 order case, 1 claim to check predicted paid that probably was not."""
    history = [v for v in verdicts if v.claim.source == "history"]
    status = sum(v.status == v.claim.actual_status for v in history) / len(history)
    code = sum(
        v.status == v.claim.actual_status and v.denial_code == v.claim.actual_code for v in history
    ) / len(history)
    assert status >= 0.98
    assert code >= 0.98


def test_configured_priority_is_what_the_history_teaches(verdicts: list[Verdict]) -> None:
    learned = learn_priority(verdicts)
    configured = {p: r.priority.order for p, r in load_rules().payers.items()}
    assert learned == configured


def test_predict_writes_one_row_per_claim_to_check(tmp_path: Path) -> None:
    predictions, details = tmp_path / "predictions.csv", tmp_path / "details.csv"
    args = ["predict", "--predictions", str(predictions), "--details", str(details)]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    out = pl.read_csv(predictions)
    assert out.columns == ["claim_id", "status", "denial_code"]
    assert out.height == 546
    assert set(out["status"]) == {"paid", "denied"}
    assert (
        out.filter(pl.col("status") == "paid")["denial_code"].null_count()
        == out.filter(pl.col("status") == "paid").height
    )
