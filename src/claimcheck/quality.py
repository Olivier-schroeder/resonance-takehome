"""Data-quality checks on the cleaned tables, and the markdown report.

Severity:
- error:   a pipeline expectation is broken (should be 0); the CLI exits non-zero.
- warning: a data problem that affects results; we state how we handle it.
- info:    noted, often a denial signal we deliberately keep (e.g. missing auth_id -> D07).
"""

from dataclasses import dataclass
from typing import Literal

import polars as pl

from claimcheck.clean import CleanTables
from claimcheck.ingest import RawTables

# Rate per 15-minute unit. Observed in the history: billed_amount = units x rate on every row.
RATE_PER_UNIT: dict[str, float] = {"T1019": 6.10, "T1005": 4.80, "S5125": 5.40}
MODIFIERS = ["U1", "U2", "U3"]
FREQUENCY_CODES = ["1", "7"]  # 1 = new claim, 7 = corrected claim
STATUSES = ["paid", "denied"]
EVV_STATUSES = ["verified", "manual_edit_pending", "rejected"]
CLAIM_KEY = ["patient_id", "service_code", "date_of_service", "payer"]

Severity = Literal["error", "warning", "info"]
SEVERITY_ORDER: list[Severity] = ["error", "warning", "info"]


@dataclass(frozen=True)
class Finding:
    severity: Severity
    table: str
    check: str
    rows: int
    decision: str


def _count(df: pl.DataFrame, condition: pl.Expr) -> int:
    return df.filter(condition).height


def check_claims(df: pl.DataFrame, table: str) -> list[Finding]:
    rate = pl.col("service_code").replace_strict(RATE_PER_UNIT, default=None)
    billed_off = (pl.col("billed_amount") - pl.col("units") * rate).abs() > 0.005
    return [
        Finding(
            "error",
            table,
            "claim_id not unique",
            df.height - df["claim_id"].n_unique(),
            "Investigate; every claim must be one row.",
        ),
        Finding(
            "error",
            table,
            "submitted before date of service",
            _count(df, pl.col("submitted_date") < pl.col("date_of_service")),
            "Investigate; impossible ordering.",
        ),
        Finding(
            "error",
            table,
            "unknown service code",
            _count(df, ~pl.col("service_code").is_in(list(RATE_PER_UNIT))),
            "Investigate; no rules exist for it.",
        ),
        Finding(
            "error",
            table,
            "unknown frequency code",
            _count(df, ~pl.col("frequency_code").is_in(FREQUENCY_CODES)),
            "Investigate; only 1 (new) and 7 (corrected) are defined.",
        ),
        Finding(
            "warning",
            table,
            "modifier outside U1/U2/U3",
            _count(df, pl.col("modifier").is_not_null() & ~pl.col("modifier").is_in(MODIFIERS)),
            "Kept; the engine treats it as invalid where a modifier is required.",
        ),
        Finding(
            "warning",
            table,
            "billed_amount != units x rate",
            _count(df, billed_off),
            "Kept; flagged to the biller (amount does not drive payer decisions here).",
        ),
        Finding(
            "info",
            table,
            "auth_id missing",
            _count(df, pl.col("auth_id").is_null()),
            "Kept as null: it is the signal for D07 (authorization number missing).",
        ),
    ]


def check_duplicate_claims(history: pl.DataFrame, to_check: pl.DataFrame) -> list[Finding]:
    """A new claim (frequency 1) that repeats an earlier claim's patient, service, date of
    service and payer is a duplicate, whatever happened to the first (help article). Both
    files form one stream in submission order, so a claim to check can repeat a past one."""
    columns = [*CLAIM_KEY, "claim_id", "submitted_date", "frequency_code"]
    stream = pl.concat(
        [
            history.select(columns).with_columns(source=pl.lit("claims_history")),
            to_check.select(columns).with_columns(source=pl.lit("claims_to_check")),
        ]
    ).sort("submitted_date", "claim_id")  # same-day order unknown: claim_id breaks ties
    position_in_key = pl.int_range(pl.len()).over(CLAIM_KEY)
    repeats = stream.filter((position_in_key > 0) & (pl.col("frequency_code") == "1"))
    counts = dict(repeats.group_by("source").len().iter_rows())
    return [
        Finding(
            "info",
            table,
            "new claim repeating an earlier claim (patient, service, date, payer)",
            counts.get(table, 0),
            "Kept: real duplicate claims (D05). The earlier claim is not a duplicate.",
        )
        for table in ("claims_history", "claims_to_check")
    ]


def check_labels(history: pl.DataFrame) -> list[Finding]:
    paid = pl.col("status") == "paid"
    inconsistent = (
        paid
        & (pl.col("denial_code").is_not_null() | (pl.col("paid_amount") != pl.col("billed_amount")))
    ) | (~paid & (pl.col("denial_code").is_null() | (pl.col("paid_amount") != 0)))
    amendment_3 = pl.col("remark").str.contains("(?i)amendment 3")
    unexplainable = pl.col("remark").str.contains("(?i)contact payer|under review")
    table = "claims_history"
    return [
        Finding(
            "error",
            table,
            "status not paid/denied",
            _count(history, ~pl.col("status").is_in(STATUSES)),
            "Investigate.",
        ),
        Finding(
            "error",
            table,
            "status, paid_amount and denial_code disagree",
            _count(history, inconsistent),
            "Investigate; paid = full amount and no code, denied = 0 and a code.",
        ),
        Finding(
            "warning",
            table,
            "label noise: 'amendment 3' remark coded other than D10",
            _count(history, amendment_3 & (pl.col("denial_code") != "D10")),
            "Kept as reported: we score against the code the payer reported.",
        ),
        Finding(
            "info",
            table,
            "denials with no stated reason ('contact payer', 'under review')",
            _count(history, unexplainable),
            "Cannot be predicted from the data: an accuracy ceiling.",
        ),
    ]


def check_auth_links(claims: pl.DataFrame, auths: pl.DataFrame, table: str) -> list[Finding]:
    with_auth = claims.filter(pl.col("auth_id").is_not_null())
    # Lecture 2: know the row count to expect from a merge, and check it. A left join on a
    # unique key keeps exactly the left rows; validate="m:1" makes polars enforce uniqueness.
    joined = with_auth.join(auths, on="auth_id", how="left", suffix="_auth", validate="m:1")
    if joined.height != with_auth.height:
        raise ValueError("left join changed the number of claims")

    unknown = pl.col("start_date").is_null()
    mismatch = (
        (pl.col("patient_id") != pl.col("patient_id_auth"))
        | (pl.col("payer") != pl.col("payer_id"))
        | (pl.col("service_code") != pl.col("service_code_auth"))
    )
    outside = (pl.col("date_of_service") < pl.col("start_date")) | (
        pl.col("date_of_service") > pl.col("end_date")
    )
    return [
        Finding(
            "warning",
            table,
            "auth_id not found in authorizations",
            _count(joined, unknown),
            "Kept; the engine treats it as an invalid authorization (D08).",
        ),
        Finding(
            "info",
            table,
            "authorization is for another patient, payer or service",
            _count(joined, ~unknown & mismatch),
            "Kept: signal for D08.",
        ),
        Finding(
            "info",
            table,
            "date of service outside the authorization's dates",
            _count(joined, ~unknown & outside),
            "Kept: signal for D08.",
        ),
    ]


def check_authorizations(auths: pl.DataFrame) -> list[Finding]:
    table = "authorizations"
    return [
        Finding(
            "error",
            table,
            "auth_id not unique",
            auths.height - auths["auth_id"].n_unique(),
            "Investigate; claims reference authorizations by ID.",
        ),
        Finding(
            "error",
            table,
            "end_date before start_date",
            _count(auths, pl.col("end_date") < pl.col("start_date")),
            "Investigate.",
        ),
    ]


def check_evv(evv: pl.DataFrame) -> list[Finding]:
    table = "evv_visits"
    per_day = evv.group_by("patient_id", "service_code", "service_date").len()
    return [
        Finding(
            "error",
            table,
            "clock_out not after clock_in",
            _count(evv, pl.col("clock_out") <= pl.col("clock_in")),
            "Investigate; a visit needs a positive duration.",
        ),
        Finding(
            "error",
            table,
            "unknown verification status",
            _count(evv, ~pl.col("verification_status").is_in(EVV_STATUSES)),
            "Investigate.",
        ),
        Finding(
            "info",
            table,
            "visit not verified (rejected or manual edit pending)",
            _count(evv, pl.col("verification_status") != "verified"),
            "Not evidence of care: only verified visits count (help article).",
        ),
        Finding(
            "info",
            table,
            "visit runs past midnight",
            _count(evv, pl.col("clock_out").dt.date() != pl.col("clock_in").dt.date()),
            "Belongs to the clock-in date (help article).",
        ),
        Finding(
            "info",
            table,
            "patient-service-days with more than one visit",
            _count(per_day, pl.col("len") > 1),
            "Minutes added up per day before comparing with billed units (help article).",
        ),
    ]


def check_corrections(to_check: pl.DataFrame, history: pl.DataFrame) -> list[Finding]:
    table = "claims_to_check"
    corrected = to_check.filter(pl.col("frequency_code") == "7")
    no_original = corrected.filter(pl.col("original_claim_id").is_null()).height
    not_found = corrected.join(
        history, left_on="original_claim_id", right_on="claim_id", how="anti"
    ).filter(pl.col("original_claim_id").is_not_null())
    return [
        Finding(
            "warning",
            table,
            "corrected claim without original_claim_id",
            no_original,
            "Kept; flagged to the biller.",
        ),
        Finding(
            "warning",
            table,
            "corrected claim whose original is not in the history",
            not_found.height,
            "Kept; flagged to the biller.",
        ),
        Finding(
            "info",
            table,
            "corrected claims (frequency 7): none in the history",
            corrected.height,
            "Handled per the help article only; untested against outcomes.",
        ),
    ]


def run_checks(clean: CleanTables) -> list[Finding]:
    return [
        *check_claims(clean.claims_history, "claims_history"),
        *check_claims(clean.claims_to_check, "claims_to_check"),
        *check_labels(clean.claims_history),
        *check_authorizations(clean.authorizations),
        *check_auth_links(clean.claims_history, clean.authorizations, "claims_history"),
        *check_auth_links(clean.claims_to_check, clean.authorizations, "claims_to_check"),
        *check_evv(clean.evv_visits),
        *check_duplicate_claims(clean.claims_history, clean.claims_to_check),
        *check_corrections(clean.claims_to_check, clean.claims_history),
    ]


def errors(findings: list[Finding]) -> list[Finding]:
    return [f for f in findings if f.severity == "error" and f.rows > 0]


# --- Report ---------------------------------------------------------------------------------


def _table(header: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(row) + " |" for row in rows]
    return "\n".join(lines)


def render_markdown(raw: RawTables, clean: CleanTables, findings: list[Finding]) -> str:
    names = ["claims_history", "claims_to_check", "authorizations", "evv_visits"]
    quarantined = clean.quarantine.group_by("table").len()
    q = dict(quarantined.iter_rows())
    rows_table = _table(
        ["Table", "Raw rows", "Clean rows", "Quarantined"],
        [
            [
                n,
                str(getattr(raw, n).height),
                str(getattr(clean, n).height),
                str(q.get(n, 0)),
            ]
            for n in names
        ],
    )
    changes = _table(
        ["Table", "Column", "Rule", "Rows changed"],
        [[c.table, c.column, c.rule, str(c.rows)] for c in clean.changes if c.rows > 0],
    )
    shown = [f for f in findings if f.rows > 0 or f.severity == "error"]
    shown.sort(key=lambda f: SEVERITY_ORDER.index(f.severity))
    findings_table = _table(
        ["Severity", "Table", "Check", "Rows", "Decision"],
        [[f.severity, f.table, f.check, str(f.rows), f.decision] for f in shown],
    )
    n_errors = len(errors(findings))
    status = "PASS: no errors" if n_errors == 0 else f"FAIL: {n_errors} error check(s)"
    sections = [
        "# Data-quality report",
        "Generated by `uv run claimcheck quality`. Do not edit by hand.",
        f"**Status: {status}.** Errors listed with 0 rows are checks that passed.",
        "## Rows",
        rows_table,
        "## What cleaning changed",
        changes,
        "## Findings",
        findings_table,
    ]
    return "\n\n".join(sections) + "\n"  # exactly one final newline
