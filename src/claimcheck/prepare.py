"""Build the claim stream the engine walks through: one row per claim, both files, in
submission order, with the visit and authorization facts each claim is judged on.

Why one stream: the two files share one timeline. A claim to check submitted in September
uses up authorization units before a past claim submitted in October (verified in the data:
it explains all 12 authorization-exhausted denials a history-only replay missed).
"""

import polars as pl

from claimcheck.clean import CleanTables

STREAM_COLUMNS = [
    "claim_id",
    "source",
    "agency_id",
    "payer",
    "patient_id",
    "service_code",
    "date_of_service",
    "submitted_date",
    "units",
    "auth_id",
    "modifier",
    "frequency_code",
    "original_claim_id",
    "billed_amount",
    "actual_status",  # label: history only, never an input to the claim's own verdict
    "actual_code",  # label: history only
]
VISIT_KEY = ["patient_id", "service_code", "date_of_service"]


def _checked_left_join(left: pl.DataFrame, right: pl.DataFrame, **kwargs: object) -> pl.DataFrame:
    """Left join that must keep exactly the left rows (lecture 2: check every merge)."""
    out = left.join(right, how="left", validate="m:1", **kwargs)  # type: ignore[arg-type]
    if out.height != left.height:
        raise ValueError(f"join changed the row count: {left.height} -> {out.height}")
    return out


def visits_per_day(evv: pl.DataFrame) -> pl.DataFrame:
    """EVV at the claim's level (patient x service x date). Same-day visits are added up; only
    verified visits count as evidence (help article). `verified_minutes` is null when there
    is no verified visit, so 'no evidence' and '0 minutes' are not confused."""
    verified = pl.col("verification_status") == "verified"
    return (
        evv.group_by(pl.col("patient_id"), pl.col("service_code"), pl.col("service_date"))
        .agg(
            pl.when(verified.any())
            .then(pl.col("minutes").filter(verified).sum())
            .alias("verified_minutes"),
            pl.col("verification_status").unique().sort().alias("visit_statuses"),
        )
        .rename({"service_date": "date_of_service"})
    )


def covering_authorizations(claims: pl.DataFrame, auths: pl.DataFrame) -> pl.DataFrame:
    """For each claim, an authorization that would be valid for it (used to suggest a fix)."""
    candidates = claims.select("claim_id", "patient_id", "service_code", "payer", "date_of_service")
    return (
        candidates.join(
            auths.rename({"payer_id": "payer"}),
            on=["patient_id", "service_code", "payer"],
            how="inner",
        )
        .filter(pl.col("date_of_service").is_between(pl.col("start_date"), pl.col("end_date")))
        .group_by("claim_id")
        .agg(pl.col("auth_id").sort().first().alias("covering_auth_id"))
    )


def claim_stream(clean: CleanTables) -> pl.DataFrame:
    history = clean.claims_history.with_columns(
        source=pl.lit("history"),
        actual_status=pl.col("status"),
        actual_code=pl.col("denial_code"),
    )
    to_check = clean.claims_to_check.with_columns(
        source=pl.lit("to_check"),
        actual_status=pl.lit(None, pl.String),
        actual_code=pl.lit(None, pl.String),
    )
    claims = pl.concat([history.select(STREAM_COLUMNS), to_check.select(STREAM_COLUMNS)])

    auths = clean.authorizations.rename(
        {
            "patient_id": "auth_patient_id",
            "payer_id": "auth_payer",
            "service_code": "auth_service_code",
            "start_date": "auth_start",
            "end_date": "auth_end",
        }
    )
    stream = _checked_left_join(claims, visits_per_day(clean.evv_visits), on=VISIT_KEY)
    stream = _checked_left_join(stream, auths, on="auth_id")
    stream = _checked_left_join(
        stream, covering_authorizations(claims, clean.authorizations), on="claim_id"
    )
    # Same-day submission order is unknown; claim_id breaks ties (an assumption).
    return stream.sort("submitted_date", "claim_id")
