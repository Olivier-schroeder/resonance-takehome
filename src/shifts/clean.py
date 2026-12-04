"""Clean the option 2 (open shifts) tables: explicit parsing, one spelling per value.

Rules of the game (same as the claims project):
- Raw CSVs are read as text and never changed. Cleaning returns new frames.
- Every cleaning rule is recorded as a `Change` with the number of rows it altered.
- A value that cannot be cleaned is quarantined with a reason, never guessed.
- Cleaning fixes formats only. Policy (who may cover which shift) is eligibility's job.

Run: `uv run python -m shifts.clean` writes the clean tables and the quality report.
"""

import re
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path

import polars as pl

RAW_DIR = Path("option2_open_shifts")
CLEAN_DIR = RAW_DIR / "clean"
REPORT_PATH = Path("reports/shifts_data_quality.md")

# Every skill spelling in caregivers.csv -> the role it stands for. Matched after
# lower-casing and removing dots and spaces ("P.C.A." -> "pca", "Home health aide" -> ...).
SKILLS: dict[str, str] = {
    "pca": "PCA",
    "personalcareaide": "PCA",
    "hha": "HHA",
    "homehealthaide": "HHA",
    "cna": "CNA",
}
STATUSES: dict[str, str] = {"active": "active", "on leave": "on_leave", "inactive": "inactive"}
YES_NO: dict[str, bool] = {"Y": True, "N": False}
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
CERTIFICATIONS = ["Dementia care", "Diabetic care", "Hoyer lift"]

# Expiry dates come in both formats. Slashed dates are read as US MM/DD/YYYY: a US business,
# and a slashed date with a first part above 12 fails to parse and is quarantined.
DATE_FORMATS = ("%Y-%m-%d", "%m/%d/%Y")
CERT_PATTERN = re.compile(r"^(?P<name>[A-Za-z ]+) \(exp (?P<expires>[\d/-]+)\)$")

# The free-text availability notes follow exactly three templates (checked on all 38 notes).
# A note that matches none of them is quarantined: that caregiver then has no availability.
NOTE_AVAILABLE = re.compile(r"^Available (\d\d:\d\d)-(\d\d:\d\d), not (.+)$")
NOTE_HOURS = re.compile(r"^(?:No ([A-Za-z/]+)\. )?Hours (\d\d:\d\d) to (\d\d:\d\d), text me first$")
NOTE_CAN_WORK = re.compile(r"^Can work (\d{1,2})(am|pm) to (\d{1,2})(am|pm)\. Off (.+)$")

QUARANTINE_SCHEMA = {"table": pl.String, "row_id": pl.String, "reason": pl.String}


@dataclass(frozen=True)
class Change:
    table: str
    column: str
    rule: str
    rows: int


@dataclass(frozen=True)
class CleanShiftTables:
    open_shifts: pl.DataFrame
    schedule_week: pl.DataFrame
    caregivers: pl.DataFrame
    caregiver_certifications: pl.DataFrame
    availability: pl.DataFrame
    patients: pl.DataFrame
    caregiver_history: pl.DataFrame
    patient_caregiver_history: pl.DataFrame
    quarantine: pl.DataFrame
    changes: list[Change] = field(default_factory=list)


# --- Small parsers, each tested on its own ---------------------------------------------------


def parse_skills(text: str) -> list[str] | None:
    """'P.C.A./hha; CNA' -> ['CNA', 'HHA', 'PCA']. None if any part is unknown."""
    roles = set()
    for part in re.split(r"[;,/]", text):
        key = part.lower().replace(".", "").replace(" ", "")
        if key not in SKILLS:
            return None
        roles.add(SKILLS[key])
    return sorted(roles)


def parse_certifications(text: str) -> list[tuple[str, str]] | None:
    """'Hoyer lift (exp 12/19/2026); ...' -> [('Hoyer lift', '12/19/2026'), ...]. None if bad."""
    certs = []
    for part in text.split(";"):
        match = CERT_PATTERN.match(part.strip())
        if match is None or match["name"] not in CERTIFICATIONS:
            return None
        certs.append((match["name"], match["expires"]))
    return certs


def _days_off(text: str, separator: str) -> list[str] | None:
    if text in ("any day off", "never"):
        return []
    days = [day.strip() for day in text.split(separator)]
    return days if all(day in WEEKDAYS for day in days) else None


def _clock(hour: str, half: str) -> str:
    """'6', 'pm' -> '18:00'; '12', 'am' -> '00:00'."""
    value = int(hour) % 12 + (12 if half == "pm" else 0)
    return f"{value:02d}:00"


def parse_note(note: str) -> tuple[str, str, list[str]] | None:
    """Availability note -> (start, end, days off), or None if it matches no template."""
    if match := NOTE_AVAILABLE.match(note):
        start, end, off = match.group(1), match.group(2), _days_off(match.group(3), ",")
    elif match := NOTE_HOURS.match(note):
        start, end = match.group(2), match.group(3)
        off = _days_off(match.group(1), "/") if match.group(1) else []
    elif match := NOTE_CAN_WORK.match(note):
        start, end = _clock(match.group(1), match.group(2)), _clock(match.group(3), match.group(4))
        off = _days_off(match.group(5), " and ")
    else:
        return None
    if off is None or not time.fromisoformat(start) < time.fromisoformat(end):
        return None
    return start, end, off


def parse_date(column: str) -> pl.Expr:
    text = pl.col(column).str.strip_chars()
    return pl.coalesce([text.str.strptime(pl.Date, fmt, strict=False) for fmt in DATE_FORMATS])


def parse_time(column: str) -> pl.Expr:
    return pl.col(column).str.strptime(pl.Time, "%H:%M", strict=False)


def split_list(column: str) -> pl.Expr:
    """'Spanish; English' -> ['Spanish', 'English']; null -> []."""
    parts = pl.col(column).str.split(";").list.eval(pl.element().str.strip_chars())
    return pl.when(pl.col(column).is_null()).then(pl.lit([], pl.List(pl.String))).otherwise(parts)


# --- Cleaning, one table at a time -----------------------------------------------------------


class _Cleaner:
    def __init__(self) -> None:
        self.changes: list[Change] = []
        self.quarantined: list[dict[str, str]] = []

    def record(self, table: str, column: str, rule: str, rows: int) -> None:
        self.changes.append(Change(table, column, rule, rows))

    def quarantine(self, table: str, row_ids: list[str], reason: str) -> None:
        self.quarantined += [{"table": table, "row_id": r, "reason": reason} for r in row_ids]

    def visits(self, raw: pl.DataFrame, table: str, id_col: str) -> pl.DataFrame:
        """Shared by open_shifts and schedule_week: date, start and end as real types."""
        out = raw.with_columns(
            pl.col("date").str.strptime(pl.Date, "%Y-%m-%d", strict=False),
            parse_time("start"),
            parse_time("end"),
        ).with_columns(
            start_at=pl.col("date").dt.combine(pl.col("start")),
            end_at=pl.col("date").dt.combine(pl.col("end")),
        )
        bad = out.filter(
            pl.any_horizontal(pl.col("date", "start", "end").is_null())
            | (pl.col("end") <= pl.col("start"))
        )
        self.quarantine(table, bad[id_col].to_list(), "unreadable date/time or end before start")
        return out.filter(~pl.col(id_col).is_in(bad[id_col].implode()))

    def open_shifts(self, raw: pl.DataFrame) -> pl.DataFrame:
        out = self.visits(raw, "open_shifts", "shift_id")
        out = out.with_columns(
            pl.col("reported_at").str.strptime(pl.Datetime("us"), "%Y-%m-%d %H:%M", strict=False),
            pl.col("call_out_reason").str.strip_chars(),
        ).with_columns(
            notice_minutes=(pl.col("start_at") - pl.col("reported_at")).dt.total_minutes()
        )
        return out

    def schedule_week(self, raw: pl.DataFrame, open_ids: pl.Series) -> pl.DataFrame:
        out = self.visits(raw, "schedule_week", "visit_id")
        # Every open shift is also in the schedule, still under the caregiver who called out.
        # Flag it, so eligibility does not count that caregiver (or that slot) as busy.
        out = out.with_columns(is_open_shift=pl.col("visit_id").is_in(open_ids.implode()))
        self.record(
            "schedule_week",
            "is_open_shift",
            "flag visits that are open shifts",
            int(out["is_open_shift"].sum()),
        )
        return out

    def caregivers(self, raw: pl.DataFrame) -> tuple[pl.DataFrame, pl.DataFrame]:
        skills = [parse_skills(s) for s in raw["skills"]]
        bad_skills = [cid for cid, s in zip(raw["caregiver_id"], skills, strict=True) if s is None]
        self.quarantine("caregivers", bad_skills, "unknown skill spelling")
        self.record(
            "caregivers",
            "skills",
            f"{raw['skills'].n_unique()} spellings -> list of PCA/HHA/CNA",
            raw.height,
        )

        out = raw.with_columns(
            pl.Series("skills", skills, dtype=pl.List(pl.String)),
            pl.col("status").replace_strict(STATUSES, default=None),
            split_list("languages").alias("languages"),
            pl.col("home_lat", "home_lon").cast(pl.Float64, strict=False),
            pl.col("has_car", "overtime_ok").replace_strict(
                YES_NO, default=None, return_dtype=pl.Boolean
            ),
            pl.col("max_weekly_hours").cast(pl.Int64, strict=False),
            pl.col("availability_notes")
            .str.contains("text me first")
            .fill_null(False)
            .alias("text_me_first"),
        ).drop("certifications")
        self.record(
            "caregivers",
            "status",
            "'on leave' -> 'on_leave'",
            int((raw["status"] == "on leave").sum()),
        )
        self.record("caregivers", "has_car, overtime_ok", "Y/N -> true/false", 2 * out.height)

        required = ["status", "home_lat", "home_lon", "has_car", "overtime_ok", "max_weekly_hours"]
        bad = out.filter(pl.any_horizontal(pl.col(required).is_null()))["caregiver_id"].to_list()
        self.quarantine("caregivers", bad, "unreadable status, location, Y/N or hours")
        out = out.filter(~pl.col("caregiver_id").is_in(bad_skills + bad))
        return out, self._certifications(raw)

    def _certifications(self, raw: pl.DataFrame) -> pl.DataFrame:
        """One row per caregiver x certification, with the expiry as a real date."""
        rows = []
        for cid, text in raw.select("caregiver_id", "certifications").iter_rows():
            if text is None:
                continue
            certs = parse_certifications(text)
            if certs is None:
                self.quarantine("caregivers", [cid], f"unreadable certifications: {text}")
                continue
            rows += [{"caregiver_id": cid, "certification": n, "expires": e} for n, e in certs]
        long = pl.DataFrame(
            rows,
            schema={"caregiver_id": pl.String, "certification": pl.String, "expires": pl.String},
        )
        slashed = int(long["expires"].str.contains("/").sum())
        out = long.with_columns(expires=parse_date("expires"))
        self.record("caregiver_certifications", "expires", "MM/DD/YYYY -> date", slashed)
        bad = out.filter(pl.col("expires").is_null())["caregiver_id"].to_list()
        self.quarantine("caregiver_certifications", bad, "unreadable expiry date")
        return out.filter(pl.col("expires").is_not_null())

    def availability(self, form: pl.DataFrame, caregivers: pl.DataFrame) -> pl.DataFrame:
        """Form rows plus parsed notes, one table: caregiver x weekday x start/end."""
        form_out = form.with_columns(parse_time("start"), parse_time("end"), source=pl.lit("form"))
        bad = form_out.filter(
            pl.any_horizontal(pl.col("start", "end").is_null())
            | (pl.col("end") <= pl.col("start"))
            | ~pl.col("weekday").is_in(WEEKDAYS)
        )
        self.quarantine("availability", bad["caregiver_id"].to_list(), "unreadable form row")
        form_out = form_out.join(
            bad.select("caregiver_id", "weekday"), on=["caregiver_id", "weekday"], how="anti"
        )

        rows = []
        noted = caregivers.filter(pl.col("availability_notes").is_not_null())
        for cid, note in noted.select("caregiver_id", "availability_notes").iter_rows():
            parsed = parse_note(note)
            if parsed is None:
                self.quarantine("caregivers", [cid], f"availability note not understood: {note}")
                continue
            start, end, off = parsed
            rows += [
                {"caregiver_id": cid, "weekday": d, "start": start, "end": end}
                for d in WEEKDAYS
                if d not in off
            ]
        notes_out = pl.DataFrame(rows, schema={c: pl.String for c in form.columns}).with_columns(
            parse_time("start"), parse_time("end"), source=pl.lit("notes")
        )
        self.record("availability", "(rows)", "free-text notes -> weekday rows", notes_out.height)
        return pl.concat([form_out, notes_out])

    def patients(self, raw: pl.DataFrame) -> pl.DataFrame:
        gender = pl.col("caregiver_gender").str.strip_chars().str.to_lowercase()
        out = raw.with_columns(
            pl.col("home_lat", "home_lon").cast(pl.Float64, strict=False),
            split_list("required_certifications").alias("required_certifications"),
            split_list("blocked_caregivers").alias("blocked_caregivers"),
            gender_rule=gender.str.extract(r"^(none|prefers|requires)"),
            gender_wanted=gender.str.extract(r"(female|male)$").replace(
                {"female": "F", "male": "M"}
            ),
        ).drop("caregiver_gender")
        self.record(
            "patients", "caregiver_gender", "split into gender_rule + gender_wanted", out.height
        )
        bad = out.filter(
            pl.any_horizontal(pl.col("home_lat", "home_lon", "gender_rule").is_null())
            | ((pl.col("gender_rule") != "none") & pl.col("gender_wanted").is_null())
            | ~pl.col("care_needs").is_in(["PCA", "HHA"])
            | ~pl.col("required_certifications")
            .list.eval(pl.element().is_in(CERTIFICATIONS))
            .list.all()
        )["patient_id"].to_list()
        self.quarantine("patients", bad, "unreadable location, gender rule, needs or certs")
        return out.filter(~pl.col("patient_id").is_in(bad))

    def counts(self, raw: pl.DataFrame, table: str, id_cols: list[str]) -> pl.DataFrame:
        """History tables: every other column is a whole number."""
        number_cols = [c for c in raw.columns if c not in id_cols]
        out = raw.with_columns(pl.col(number_cols).cast(pl.Int64, strict=False))
        bad = out.filter(
            pl.any_horizontal(pl.col(number_cols).is_null() | (pl.col(number_cols) < 0))
        )
        self.quarantine(table, bad[id_cols[0]].to_list(), "count missing or negative")
        return out.join(bad.select(id_cols), on=id_cols, how="anti")


def clean(raw: dict[str, pl.DataFrame]) -> CleanShiftTables:
    """Clean every table. `raw` maps file stem -> frame read as strings."""
    c = _Cleaner()
    open_shifts = c.open_shifts(raw["open_shifts"])
    caregivers, certifications = c.caregivers(raw["caregivers"])
    history = c.counts(raw["caregiver_history"], "caregiver_history", ["caregiver_id"])
    bad_history = history.filter(pl.col("offers_accepted_90d") > pl.col("shift_offers_90d"))
    c.quarantine(
        "caregiver_history", bad_history["caregiver_id"].to_list(), "more offers accepted than made"
    )
    return CleanShiftTables(
        open_shifts=open_shifts,
        schedule_week=c.schedule_week(raw["schedule_week"], open_shifts["shift_id"]),
        caregivers=caregivers,
        caregiver_certifications=certifications,
        availability=c.availability(raw["availability"], raw["caregivers"]),
        patients=c.patients(raw["patients"]),
        caregiver_history=history.join(
            bad_history.select("caregiver_id"), on="caregiver_id", how="anti"
        ),
        patient_caregiver_history=c.counts(
            raw["patient_caregiver_history"],
            "patient_caregiver_history",
            ["caregiver_id", "patient_id"],
        ),
        quarantine=pl.DataFrame(c.quarantined, schema=QUARANTINE_SCHEMA),
        changes=c.changes,
    )


def read_raw(raw_dir: Path = RAW_DIR) -> dict[str, pl.DataFrame]:
    """Every CSV as text: no type is inferred, each one is parsed explicitly above."""
    return {p.stem: pl.read_csv(p, infer_schema=False) for p in sorted(raw_dir.glob("*.csv"))}
