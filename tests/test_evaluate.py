"""Evaluation: metrics on toy frames, the walk-forward guards, and the real-data numbers."""

import datetime as dt

import polars as pl
import pytest

from claimcheck.clean import clean
from claimcheck.evaluate import (
    VARIANTS,
    accuracy,
    bootstrap_ci,
    documents_only,
    error_costs,
    known_before,
    per_code,
    rules_for_fold,
    walk_forward,
)
from claimcheck.ingest import load_raw
from claimcheck.prepare import claim_stream
from claimcheck.rules import load_rules

RULES = load_rules()


def _results(*rows: tuple[str, str | None, str, str | None, float]) -> pl.DataFrame:
    """(actual_status, actual_code, status, denial_code, billed_amount) per claim."""
    return pl.DataFrame(
        rows,
        schema=["actual_status", "actual_code", "status", "denial_code", "billed_amount"],
        orient="row",
    )


TOY = _results(
    ("paid", None, "paid", None, 10.0),  # right
    ("denied", "D09", "denied", "D09", 20.0),  # right
    ("denied", "D03", "denied", "D09", 30.0),  # status right, code wrong
    ("denied", "D99", "paid", None, 40.0),  # missed denial (costly)
    ("paid", None, "denied", "D05", 50.0),  # false alarm
)


def test_accuracy_separates_status_and_code() -> None:
    assert accuracy(TOY) == (0.6, 0.4)


def test_per_code_precision_and_recall() -> None:
    d09 = per_code(TOY).filter(pl.col("code") == "D09").row(0, named=True)
    assert (d09["actual"], d09["predicted"]) == (1, 2)
    assert d09["precision"] == 0.5
    assert d09["recall"] == 1.0


def test_error_costs() -> None:
    costs = error_costs(TOY)
    assert (costs["missed_denials"], costs["missed_denials_usd"]) == (1, 40.0)
    assert (costs["false_alarms"], costs["false_alarms_usd"]) == (1, 50.0)
    assert costs["denied_usd"] == 90.0
    assert costs["caught_usd"] == 50.0  # D09 and D03 claims flagged
    assert costs["caught_fixable_usd"] == 20.0  # D03 (late filing) cannot be fixed


def test_bootstrap_interval_brackets_the_estimate() -> None:
    ci = bootstrap_ci(pl.concat([TOY] * 20), samples=200)
    status, code = accuracy(TOY)
    assert ci["status"][0] <= status <= ci["status"][1]
    assert ci["code"][0] <= code <= ci["code"][1]


def test_documents_only_drops_just_the_inferred_rule() -> None:
    docs = documents_only(RULES)
    assert docs.payers["PY03"].billing_increment is None
    assert docs.payers["PY02"].daily_unit_max == RULES.payers["PY02"].daily_unit_max


def test_training_needs_both_dates_before_the_test_month() -> None:
    """Leakage guard: a claim submitted during the test month is not training data, even if
    its date of service is earlier (its outcome was not yet known)."""
    claims = pl.DataFrame(
        {
            "claim_id": ["known", "submitted_late", "test_month"],
            "source": ["history"] * 3,
            "date_of_service": [dt.date(2026, 7, 20), dt.date(2026, 7, 25), dt.date(2026, 8, 3)],
            "submitted_date": [dt.date(2026, 7, 28), dt.date(2026, 8, 2), dt.date(2026, 8, 9)],
        }
    )
    assert claims.filter(known_before(8))["claim_id"].to_list() == ["known"]


# --- Real data ------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def stream() -> pl.DataFrame:
    return claim_stream(clean(load_raw()))


@pytest.fixture(scope="module")
def wf(stream: pl.DataFrame) -> pl.DataFrame:
    return walk_forward(stream, RULES)


def test_inferred_rule_is_only_known_once_training_shows_it(stream: pl.DataFrame) -> None:
    v2 = VARIANTS[1]
    july = rules_for_fold(RULES, stream, v2, 7)  # June has no whole-hours denials
    august = rules_for_fold(RULES, stream, v2, 8)
    assert july.payers["PY03"].billing_increment is None
    assert august.payers["PY03"].billing_increment is not None


def test_every_variant_scores_every_test_claim_once(wf: pl.DataFrame) -> None:
    sizes = wf.group_by("variant").agg(pl.len(), pl.col("claim_id").n_unique().alias("unique"))
    assert sizes["len"].to_list() == [3042] * 3
    assert sizes["unique"].to_list() == [3042] * 3


def test_walk_forward_accuracy(wf: pl.DataFrame) -> None:
    """Regression guard on the honest numbers (report: reports/evaluation.md)."""
    v1 = accuracy(wf.filter(pl.col("variant") == "V1"))
    v3 = accuracy(wf.filter(pl.col("variant") == "V3"))
    assert v3[0] >= 0.975  # paid/denied
    assert v3[1] >= 0.965  # exact code
    assert v3[1] > v1[1]  # learning the priority order helps
