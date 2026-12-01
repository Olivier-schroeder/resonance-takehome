"""Read the raw case data.

Every column is read as text. Types are parsed explicitly in `clean.py`, so nothing is
silently guessed (e.g. a US date read as a string in one file and a date in another).
Empty fields become null.
"""

from dataclasses import dataclass
from pathlib import Path

import polars as pl

RAW_DIR = Path(__file__).resolve().parents[2] / "data" / "raw"


@dataclass(frozen=True)
class RawTables:
    claims_history: pl.DataFrame
    claims_to_check: pl.DataFrame
    authorizations: pl.DataFrame
    evv_visits: pl.DataFrame


def read_csv_as_text(path: Path) -> pl.DataFrame:
    return pl.read_csv(path, infer_schema=False)


def load_raw(raw_dir: Path = RAW_DIR) -> RawTables:
    return RawTables(
        claims_history=read_csv_as_text(raw_dir / "claims_history.csv"),
        claims_to_check=read_csv_as_text(raw_dir / "claims_to_check.csv"),
        authorizations=read_csv_as_text(raw_dir / "authorizations.csv"),
        evv_visits=read_csv_as_text(raw_dir / "evv_visits.csv"),
    )
