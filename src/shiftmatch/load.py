"""Read the option-2 CSVs (all as strings) and parse every field explicitly into typed records.

Messy client fields are normalised by small pure functions (tested one by one). Anything we
cannot parse raises, rather than being silently guessed.

Observation levels: caregiver (one row each, history joined 1:1), patient, visit (one
scheduled visit), open shift, and caregiver x patient pair (visit counts).
"""

import datetime as dt
import re
from dataclasses import dataclass, field
from pathlib import Path

import polars as pl

DATA_DIR = Path(__file__).resolve().parents[2] / "data" / "raw" / "option2_open_shifts"

WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
SKILL_ALIASES = {
    "pca": "PCA",
    "p.c.a.": "PCA",
    "personal care aide": "PCA",
    "hha": "HHA",
    "h.h.a.": "HHA",
    "home health aide": "HHA",
    "cna": "CNA",
    "c.n.a.": "CNA",
}
CERT_DATE_FORMATS = ("%Y-%m-%d", "%m/%d/%Y")
GENDER_RULES = {
    "none": ("none", None),
    "prefers female": ("prefers", "F"),
    "prefers male": ("prefers", "M"),
    "requires female": ("requires", "F"),
    "requires male": ("requires", "M"),
}


@dataclass(frozen=True)
class Window:
    start: dt.time
    end: dt.time


@dataclass(frozen=True)
class Availability:
    """Weekly hours by weekday ('Mon'...'Sun'); days not listed are unavailable."""

    by_weekday: dict[str, Window]
    source: str  # "form" (availability.csv) or "notes" (free text in caregivers.csv)
    text_first: bool = False  # the note asks the coordinator to text first


@dataclass(frozen=True)
class Caregiver:
    caregiver_id: str
    name: str
    agency_id: str
    status: str
    gender: str
    languages: frozenset[str]
    skills: frozenset[str]
    certifications: dict[str, dt.date]  # certification -> expiry date
    home: tuple[float, float]
    has_car: bool
    max_weekly_hours: float
    overtime_ok: bool
    availability: Availability
    offers_90d: int
    accepted_90d: int
    no_shows_90d: int
    median_response_minutes: float


@dataclass(frozen=True)
class Patient:
    patient_id: str
    agency_id: str
    home: tuple[float, float]
    language: str
    care_needs: str
    required_certifications: frozenset[str]
    gender_rule: str  # "none", "prefers" or "requires"
    gender: str | None
    blocked_caregivers: frozenset[str]


@dataclass(frozen=True)
class Visit:
    visit_id: str
    caregiver_id: str
    patient_id: str
    start: dt.datetime
    end: dt.datetime

    @property
    def hours(self) -> float:
        return (self.end - self.start).total_seconds() / 3600


@dataclass(frozen=True)
class OpenShift:
    shift_id: str
    patient_id: str
    start: dt.datetime
    end: dt.datetime
    original_caregiver_id: str
    reported_at: dt.datetime
    call_out_reason: str


@dataclass
class Data:
    caregivers: dict[str, Caregiver]
    patients: dict[str, Patient]
    schedule: list[Visit]  # visits still to be worked (called-out shifts removed)
    open_shifts: list[OpenShift]
    visit_counts: dict[tuple[str, str], int]  # (caregiver_id, patient_id) -> visits, 12 months
    notes: list[str] = field(default_factory=list)  # what loading changed or dropped


# --- field parsers -------------------------------------------------------------------------


def split_list(text: str | None, separators: str = ";,/") -> list[str]:
    """'pca; H.H.A./cna' -> ['pca', 'H.H.A.', 'cna']; None -> []."""
    if not text:
        return []
    return [p.strip() for p in re.split(f"[{re.escape(separators)}]", text) if p.strip()]


def parse_skills(text: str | None) -> frozenset[str]:
    """Normalise the many spellings ('P.C.A.', 'Home health aide', 'pca/hha') to PCA/HHA/CNA."""
    skills = set()
    for part in split_list(text):
        key = part.lower()
        if key not in SKILL_ALIASES:
            raise ValueError(f"unknown skill {part!r}")
        skills.add(SKILL_ALIASES[key])
    return frozenset(skills)


def parse_date(text: str) -> dt.date:
    """Certification expiry dates come as 2026-12-19 or 07/24/2027 (US month first)."""
    for fmt in CERT_DATE_FORMATS:
        try:
            return dt.datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"unknown date format {text!r}")


def parse_certifications(text: str | None) -> dict[str, dt.date]:
    """'Dementia care (exp 2027-12-20); Hoyer lift (exp 07/03/2027)' -> {name: expiry}."""
    certs = {}
    for part in split_list(text, ";"):
        m = re.fullmatch(r"(.+?)\s*\(exp ([\d/-]+)\)", part)
        if not m:
            raise ValueError(f"unparseable certification {part!r}")
        certs[m[1]] = parse_date(m[2])
    return certs


def parse_clock(text: str) -> dt.time:
    """'07:00' -> 07:00; '6am' / '3pm' / '12pm' -> 06:00 / 15:00 / 12:00."""
    m = re.fullmatch(r"(\d{1,2})(am|pm)", text)
    if m:
        hour = int(m[1]) % 12 + (12 if m[2] == "pm" else 0)
        return dt.time(hour)
    return dt.datetime.strptime(text, "%H:%M").time()


def parse_days(text: str) -> set[str]:
    """'Tue, Wed' / 'Fri and Sat' / 'Tue/Fri' -> {'Tue', ...}; 'never' / 'any day off' -> {}."""
    if text in ("never", "any day off"):
        return set()
    days = set(split_list(text.replace(" and ", ","), ",/"))
    if not days <= set(WEEKDAYS):
        raise ValueError(f"unknown weekday in {text!r}")
    return days


# The three templates the free-text notes use (all 38 notes match one of them).
NOTE_PATTERNS = [
    re.compile(r"Available (?P<start>\d\d:\d\d)-(?P<end>\d\d:\d\d), not (?P<off>.+)"),
    re.compile(r"Can work (?P<start>\d{1,2}[ap]m) to (?P<end>\d{1,2}[ap]m)\. Off (?P<off>.+)"),
    re.compile(
        r"(?:No (?P<off>[A-Za-z/]+)\. )?Hours (?P<start>\d\d:\d\d) to (?P<end>\d\d:\d\d)"
        r"(?P<text_first>, text me first)?"
    ),
]


def parse_availability_note(note: str) -> Availability:
    """Turn a free-text availability note into the same shape as the availability form."""
    for pattern in NOTE_PATTERNS:
        m = pattern.fullmatch(note.strip())
        if m:
            parts = m.groupdict()
            window = Window(parse_clock(parts["start"]), parse_clock(parts["end"]))
            off = parse_days(parts["off"]) if parts["off"] else set()
            return Availability(
                by_weekday={day: window for day in WEEKDAYS if day not in off},
                source="notes",
                text_first=bool(parts.get("text_first")),
            )
    raise ValueError(f"unparseable availability note {note!r}")


def parse_flag(text: str) -> bool:
    if text not in ("Y", "N"):
        raise ValueError(f"expected Y/N, got {text!r}")
    return text == "Y"


def at(date: str, clock: str) -> dt.datetime:
    return dt.datetime.combine(dt.date.fromisoformat(date), parse_clock(clock))


# --- tables -------------------------------------------------------------------------------


def read(name: str, data_dir: Path) -> list[dict[str, str | None]]:
    """Read a CSV with every column as a string (types are parsed explicitly afterwards)."""
    frame = pl.read_csv(data_dir / f"{name}.csv", infer_schema=False)
    return frame.with_columns(pl.all().str.strip_chars().replace("", None)).to_dicts()


def req(row: dict[str, str | None], key: str) -> str:
    value = row[key]
    if value is None:
        raise ValueError(f"missing {key} in {row}")
    return value


def load(data_dir: Path = DATA_DIR) -> Data:
    notes: list[str] = []

    form: dict[str, dict[str, Window]] = {}
    for row in read("availability", data_dir):
        days = form.setdefault(req(row, "caregiver_id"), {})
        days[req(row, "weekday")] = Window(
            parse_clock(req(row, "start")), parse_clock(req(row, "end"))
        )

    history = {req(r, "caregiver_id"): r for r in read("caregiver_history", data_dir)}

    caregivers = {}
    for row in read("caregivers", data_dir):
        cid = req(row, "caregiver_id")
        if cid in form:  # the form is the structured source; no caregiver has both
            availability = Availability(form[cid], source="form")
        elif row["availability_notes"]:
            availability = parse_availability_note(row["availability_notes"])
        else:
            availability = Availability({}, source="none")
            notes.append(f"{cid}: no availability on file, treated as unavailable")
        h = history[cid]  # every caregiver has a history row (asserted in tests)
        caregivers[cid] = Caregiver(
            caregiver_id=cid,
            name=req(row, "name"),
            agency_id=req(row, "agency_id"),
            status=req(row, "status"),
            gender=req(row, "gender"),
            languages=frozenset(split_list(row["languages"], ";")),
            skills=parse_skills(row["skills"]),
            certifications=parse_certifications(row["certifications"]),
            home=(float(req(row, "home_lat")), float(req(row, "home_lon"))),
            has_car=parse_flag(req(row, "has_car")),
            max_weekly_hours=float(req(row, "max_weekly_hours")),
            overtime_ok=parse_flag(req(row, "overtime_ok")),
            availability=availability,
            offers_90d=int(req(h, "shift_offers_90d")),
            accepted_90d=int(req(h, "offers_accepted_90d")),
            no_shows_90d=int(req(h, "no_shows_90d")),
            median_response_minutes=float(req(h, "median_response_minutes")),
        )

    patients = {}
    for row in read("patients", data_dir):
        rule, gender = GENDER_RULES[req(row, "caregiver_gender")]
        pid = req(row, "patient_id")
        patients[pid] = Patient(
            patient_id=pid,
            agency_id=req(row, "agency_id"),
            home=(float(req(row, "home_lat")), float(req(row, "home_lon"))),
            language=req(row, "language"),
            care_needs=req(row, "care_needs"),
            required_certifications=frozenset(split_list(row["required_certifications"], ";")),
            gender_rule=rule,
            gender=gender,
            blocked_caregivers=frozenset(split_list(row["blocked_caregivers"], ";,")),
        )

    open_shifts = [
        OpenShift(
            shift_id=req(r, "shift_id"),
            patient_id=req(r, "patient_id"),
            start=at(req(r, "date"), req(r, "start")),
            end=at(req(r, "date"), req(r, "end")),
            original_caregiver_id=req(r, "original_caregiver_id"),
            reported_at=dt.datetime.strptime(req(r, "reported_at"), "%Y-%m-%d %H:%M"),
            call_out_reason=req(r, "call_out_reason"),
        )
        for r in read("open_shifts", data_dir)
    ]

    # Called-out shifts are still listed in the schedule under the original caregiver; they
    # no longer hold that caregiver's time, so drop them before checking clashes and hours.
    open_ids = {s.shift_id for s in open_shifts}
    rows = read("schedule_week", data_dir)
    schedule = [
        Visit(
            visit_id=req(r, "visit_id"),
            caregiver_id=req(r, "caregiver_id"),
            patient_id=req(r, "patient_id"),
            start=at(req(r, "date"), req(r, "start")),
            end=at(req(r, "date"), req(r, "end")),
        )
        for r in rows
        if req(r, "visit_id") not in open_ids
    ]
    notes.append(f"schedule: dropped {len(rows) - len(schedule)} called-out visits (= open shifts)")

    visit_counts = {
        (req(r, "caregiver_id"), req(r, "patient_id")): int(req(r, "visits_last_12_months"))
        for r in read("patient_caregiver_history", data_dir)
    }
    return Data(caregivers, patients, schedule, open_shifts, visit_counts, notes)
