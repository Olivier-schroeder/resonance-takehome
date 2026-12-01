"""Clean the raw tables: explicit parsing, normalised codes, exact duplicate rows dropped.

Every rule is deterministic and recorded as a `Change`, so the data-quality report can say
exactly what was altered. A row that cannot be cleaned is quarantined with a reason, never
guessed or imputed. Original column names are kept (they are the client's names).
"""

from dataclasses import dataclass

import polars as pl

from claimcheck.ingest import RawTables

# Payer names as they appear in the exports -> payer ID. Matched after trim + upper-case.
PAYER_IDS: dict[str, str] = {
    "PY01": "PY01",
    "NORTHWIND HP": "PY01",
    "NORTHWIND HEALTH PLAN": "PY01",
    "PY02": "PY02",
    "HARBOR MEDICAID": "PY02",
    "HARBOR MEDICAID PLAN": "PY02",
    "PY03": "PY03",
    "SUMMIT CARE": "PY03",
    "SUMMIT CARE PARTNERS": "PY03",
}

# Both formats occur in the claims files. Slashed dates are read as US MM/DD/YYYY: a US
# business, and no value has a first part above 12 (so the data cannot prove the order).
DATE_FORMATS = ("%Y-%m-%d", "%m/%d/%Y")
DATETIME_FORMAT = "%Y-%m-%d %H:%M"

CLAIM_REQUIRED = [
    "claim_id",
    "agency_id",
    "payer",
    "patient_id",
    "service_code",
    "date_of_service",
    "submitted_date",
    "units",
    "frequency_code",
    "billed_amount",
]
LABEL_REQUIRED = ["status", "paid_amount"]
QUARANTINE_SCHEMA = {"table": pl.String, "row_id": pl.String, "reason": pl.String}


@dataclass(frozen=True)
class Change:
    table: str
    column: str
    rule: str
    rows: int


@dataclass(frozen=True)
class CleanTables:
    claims_history: pl.DataFrame
    claims_to_check: pl.DataFrame
    authorizations: pl.DataFrame
    evv_visits: pl.DataFrame
    quarantine: pl.DataFrame
    changes: list[Change]


# --- One expression per cleaning rule -------------------------------------------------------


def payer_id(column: str) -> pl.Expr:
    """Map any known payer spelling to its ID. Unknown names become null (quarantined)."""
    normalised = pl.col(column).str.strip_chars().str.to_uppercase()
    return normalised.replace_strict(PAYER_IDS, default=None, return_dtype=pl.String)


def parse_date(column: str) -> pl.Expr:
    """Parse ISO or US dates. Anything else becomes null (quarantined)."""
    text = pl.col(column).str.strip_chars()
    return pl.coalesce([text.str.strptime(pl.Date, fmt, strict=False) for fmt in DATE_FORMATS])


def normalise_code(column: str) -> pl.Expr:
    """' u2' -> 'U2'. Payers treat these as the same code (checked in the history)."""
    return pl.col(column).str.strip_chars().str.to_uppercase()


# --- Bookkeeping: record changes, quarantine bad rows ---------------------------------------


class _Cleaner:
    def __init__(self) -> None:
        self.changes: list[Change] = []
        self.quarantined: list[pl.DataFrame] = []

    def apply(
        self, df: pl.DataFrame, table: str, column: str, expr: pl.Expr, rule: str
    ) -> pl.DataFrame:
        """Replace `column` with `expr` and record how many values it changed."""
        new = df.with_columns(expr.alias(column))
        changed = df[column].ne_missing(new[column].cast(pl.String)) & new[column].is_not_null()
        self.changes.append(Change(table, column, rule, int(changed.sum())))
        return new

    def drop_exact_duplicates(self, df: pl.DataFrame, table: str) -> pl.DataFrame:
        out = df.unique(maintain_order=True)
        rule = "exact duplicate row dropped (export artefact)"
        self.changes.append(Change(table, "(all columns)", rule, df.height - out.height))
        return out

    def quarantine(
        self, df: pl.DataFrame, table: str, id_column: str, required: list[str]
    ) -> pl.DataFrame:
        """Set aside rows with a missing or unparseable required value; return the rest."""
        bad = pl.any_horizontal([pl.col(c).is_null() for c in required])
        missing = pl.concat_str(
            [pl.when(pl.col(c).is_null()).then(pl.lit(c)) for c in required],
            separator=", ",
            ignore_nulls=True,
        )
        self.quarantined.append(
            df.filter(bad).select(
                pl.lit(table).alias("table"),
                pl.col(id_column).alias("row_id"),
                pl.concat_str(pl.lit("missing or invalid: "), missing).alias("reason"),
            )
        )
        return df.filter(~bad)


# --- Per table ------------------------------------------------------------------------------


def _clean_claims(c: _Cleaner, df: pl.DataFrame, table: str, labelled: bool) -> pl.DataFrame:
    df = c.apply(df, table, "payer", payer_id("payer"), "payer name mapped to payer ID")
    for col in ("date_of_service", "submitted_date"):
        df = c.apply(df, table, col, parse_date(col), "US date MM/DD/YYYY converted")
    for col in ("service_code", "modifier"):
        df = c.apply(df, table, col, normalise_code(col), "whitespace trimmed / upper-cased")

    numbers = [
        pl.col("units").cast(pl.Int64, strict=False),
        pl.col("billed_amount").cast(pl.Float64, strict=False),
    ]
    if labelled:
        numbers.append(pl.col("paid_amount").cast(pl.Float64, strict=False))
    df = df.with_columns(numbers)

    df = c.drop_exact_duplicates(df, table)
    required = CLAIM_REQUIRED + (LABEL_REQUIRED if labelled else [])
    return c.quarantine(df, table, "claim_id", required)


def _clean_authorizations(c: _Cleaner, df: pl.DataFrame) -> pl.DataFrame:
    table = "authorizations"
    df = c.apply(df, table, "payer_id", payer_id("payer_id"), "payer name mapped to payer ID")
    df = c.apply(df, table, "service_code", normalise_code("service_code"), "trimmed")
    for col in ("start_date", "end_date"):
        df = c.apply(df, table, col, parse_date(col), "US date MM/DD/YYYY converted")
    df = df.with_columns(pl.col("units_authorized").cast(pl.Int64, strict=False))
    df = c.drop_exact_duplicates(df, table)
    return c.quarantine(df, table, "auth_id", df.columns)


def _clean_evv(c: _Cleaner, df: pl.DataFrame) -> pl.DataFrame:
    table = "evv_visits"
    df = c.apply(df, table, "service_code", normalise_code("service_code"), "trimmed")
    status = pl.col("verification_status").str.strip_chars().str.to_lowercase()
    df = c.apply(df, table, "verification_status", status, "trimmed / lower-cased")
    df = df.with_columns(
        pl.col("clock_in").str.strptime(pl.Datetime, DATETIME_FORMAT, strict=False),
        pl.col("clock_out").str.strptime(pl.Datetime, DATETIME_FORMAT, strict=False),
    ).with_columns(
        # A visit belongs to the date the caregiver clocked in, even past midnight
        # (Exchange4Health help article).
        pl.col("clock_in").dt.date().alias("service_date"),
        (pl.col("clock_out") - pl.col("clock_in")).dt.total_minutes().alias("minutes"),
    )
    df = c.drop_exact_duplicates(df, table)
    return c.quarantine(df, table, "visit_id", ["visit_id", "patient_id", "clock_in", "clock_out"])


def clean(raw: RawTables) -> CleanTables:
    c = _Cleaner()
    history = _clean_claims(c, raw.claims_history, "claims_history", labelled=True)
    to_check = _clean_claims(c, raw.claims_to_check, "claims_to_check", labelled=False)
    authorizations = _clean_authorizations(c, raw.authorizations)
    evv = _clean_evv(c, raw.evv_visits)
    quarantine = pl.concat([pl.DataFrame(schema=QUARANTINE_SCHEMA), *c.quarantined])
    return CleanTables(history, to_check, authorizations, evv, quarantine, c.changes)
