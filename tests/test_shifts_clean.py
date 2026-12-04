"""Cleaning of the open-shift tables: each parser on its edge cases, then the whole pipeline
on a toy data set, then the real data pack."""

from collections.abc import Mapping, Sequence
from datetime import date, time

import polars as pl
import pytest

from shifts.clean import (
    RAW_DIR,
    CleanShiftTables,
    clean,
    parse_certifications,
    parse_note,
    parse_skills,
    read_raw,
)
from shifts.quality import errors, facts

# --- Parsers ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("pca", ["PCA"]),
        ("P.C.A./hha", ["HHA", "PCA"]),
        ("Personal care aide; Home health aide", ["HHA", "PCA"]),
        ("PCA, H.H.A., C.N.A.", ["CNA", "HHA", "PCA"]),
        ("pca; PCA", ["PCA"]),
        ("pca; nurse", None),  # unknown spelling: quarantine, never guess
    ],
)
def test_parse_skills(text: str, expected: list[str] | None) -> None:
    assert parse_skills(text) == expected


def test_parse_certifications_keeps_both_date_formats() -> None:
    text = "Dementia care (exp 12/05/2026); Hoyer lift (exp 2027-04-29)"
    assert parse_certifications(text) == [
        ("Dementia care", "12/05/2026"),
        ("Hoyer lift", "2027-04-29"),
    ]


@pytest.mark.parametrize("text", ["Wound care (exp 2027-01-01)", "Hoyer lift 2027-01-01"])
def test_parse_certifications_rejects_unknown(text: str) -> None:
    assert parse_certifications(text) is None


@pytest.mark.parametrize(
    ("note", "expected"),
    [
        ("Available 08:00-16:00, not Mon, Fri", ("08:00", "16:00", ["Mon", "Fri"])),
        ("Available 06:00-22:00, not any day off", ("06:00", "22:00", [])),
        ("No Tue/Fri. Hours 06:00 to 22:00, text me first", ("06:00", "22:00", ["Tue", "Fri"])),
        ("Hours 08:00 to 16:00, text me first", ("08:00", "16:00", [])),
        ("Can work 6am to 3pm. Off Thu and Fri and Sun", ("06:00", "15:00", ["Thu", "Fri", "Sun"])),
        ("Can work 11am to 8pm. Off never", ("11:00", "20:00", [])),
        ("Can work 12am to 12pm. Off never", ("00:00", "12:00", [])),
    ],
)
def test_parse_note_templates(note: str, expected: tuple[str, str, list[str]]) -> None:
    assert parse_note(note) == expected


@pytest.mark.parametrize(
    "note",
    [
        "Mornings only",  # no template
        "Available 08:00-16:00, not Funday",  # unknown day
        "Can work 3pm to 6am. Off never",  # overnight: not representable, so not guessed
    ],
)
def test_parse_note_rejects(note: str) -> None:
    assert parse_note(note) is None


# --- Whole pipeline on a toy data set --------------------------------------------------------


def _frame(rows: Sequence[Mapping[str, str | None]]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema={k: pl.String for k in rows[0]})


def _toy() -> dict[str, pl.DataFrame]:
    caregiver = {
        "caregiver_id": "C1",
        "name": "A",
        "agency_id": "A01",
        "status": "active",
        "gender": "F",
        "languages": "Spanish; English",
        "skills": "P.C.A./hha",
        "certifications": "Hoyer lift (exp 11/29/2026); Dementia care (exp 2026-12-01)",
        "home_lat": "40.0",
        "home_lon": "-75.1",
        "has_car": "Y",
        "max_weekly_hours": "40",
        "overtime_ok": "N",
        "availability_notes": None,
    }
    noted = caregiver | {
        "caregiver_id": "C2",
        "status": "on leave",
        "certifications": None,
        "availability_notes": "No Mon. Hours 06:00 to 15:00, text me first",
    }
    visit = {
        "caregiver_id": "C1",
        "patient_id": "P1",
        "date": "2026-11-30",
        "start": "07:00",
        "end": "10:30",
    }
    return {
        "open_shifts": _frame(
            [
                {
                    "shift_id": "S1",
                    "patient_id": "P1",
                    "date": "2026-11-30",
                    "start": "07:00",
                    "end": "10:30",
                    "original_caregiver_id": "C1",
                    "reported_at": "2026-11-30 06:30",
                    "call_out_reason": " Sick ",
                }
            ]
        ),
        "schedule_week": _frame(
            [
                visit | {"visit_id": "S1"},
                visit | {"visit_id": "S2", "start": "11:30", "end": "14:45"},
                visit | {"visit_id": "S3", "start": "12:00", "end": "11:00"},
            ]
        ),
        "caregivers": _frame([caregiver, noted]),
        "availability": _frame(
            [{"caregiver_id": "C1", "weekday": "Mon", "start": "07:00", "end": "19:15"}]
        ),
        "patients": _frame(
            [
                {
                    "patient_id": "P1",
                    "agency_id": "A01",
                    "home_lat": "40.0",
                    "home_lon": "-75.1",
                    "language": "Spanish",
                    "care_needs": "HHA",
                    "required_certifications": "Dementia care; Hoyer lift",
                    "caregiver_gender": "requires female",
                    "blocked_caregivers": "C2",
                }
            ]
        ),
        "caregiver_history": _frame(
            [
                {
                    "caregiver_id": "C1",
                    "shift_offers_90d": "10",
                    "offers_accepted_90d": "5",
                    "no_shows_90d": "0",
                    "median_response_minutes": "5",
                },
                {
                    "caregiver_id": "C2",
                    "shift_offers_90d": "3",
                    "offers_accepted_90d": "4",
                    "no_shows_90d": "0",
                    "median_response_minutes": "5",
                },
            ]
        ),
        "patient_caregiver_history": _frame(
            [{"caregiver_id": "C1", "patient_id": "P1", "visits_last_12_months": "12"}]
        ),
    }


def test_toy_caregivers_typed_and_normalised() -> None:
    t = clean(_toy())
    c1, c2 = t.caregivers.sort("caregiver_id").iter_rows(named=True)
    assert c1["skills"] == ["HHA", "PCA"]
    assert c1["languages"] == ["Spanish", "English"]
    assert (c1["has_car"], c1["overtime_ok"], c1["max_weekly_hours"]) == (True, False, 40)
    assert c2["status"] == "on_leave"
    assert (c1["text_me_first"], c2["text_me_first"]) == (False, True)


def test_toy_certifications_long_with_real_dates() -> None:
    certs = clean(_toy()).caregiver_certifications.sort("certification")
    assert certs.rows() == [
        ("C1", "Dementia care", date(2026, 12, 1)),
        ("C1", "Hoyer lift", date(2026, 11, 29)),
    ]


def test_toy_availability_merges_form_and_notes() -> None:
    avail = clean(_toy()).availability
    assert avail.filter(pl.col("source") == "form").height == 1
    c2 = avail.filter(pl.col("caregiver_id") == "C2")
    assert sorted(c2["weekday"]) == sorted(["Tue", "Wed", "Thu", "Fri", "Sat", "Sun"])
    assert set(c2["start"]) == {time(6, 0)}
    assert set(c2["end"]) == {time(15, 0)}


def test_toy_patients_gender_split_and_lists() -> None:
    p = clean(_toy()).patients.row(0, named=True)
    assert (p["gender_rule"], p["gender_wanted"]) == ("requires", "F")
    assert p["required_certifications"] == ["Dementia care", "Hoyer lift"]
    assert p["blocked_caregivers"] == ["C2"]


def test_toy_open_shift_flagged_in_schedule_and_notice_computed() -> None:
    t = clean(_toy())
    flagged = t.schedule_week.filter(pl.col("is_open_shift"))["visit_id"].to_list()
    assert flagged == ["S1"]
    shift = t.open_shifts.row(0, named=True)
    assert shift["notice_minutes"] == 30
    assert shift["call_out_reason"] == "Sick"


def test_toy_bad_rows_are_quarantined_not_guessed() -> None:
    t = clean(_toy())
    quarantined = set(t.quarantine.select("table", "row_id").iter_rows())
    assert ("schedule_week", "S3") in quarantined  # ends before it starts
    assert ("caregiver_history", "C2") in quarantined  # accepted more than offered
    assert "S3" not in t.schedule_week["visit_id"]
    assert "C2" not in t.caregiver_history["caregiver_id"]


def test_errors_catch_a_broken_id() -> None:
    raw = _toy()
    raw["open_shifts"] = raw["open_shifts"].with_columns(patient_id=pl.lit("P9"))
    assert any("unknown patient" in e for e in errors(clean(raw)))


# --- The real data pack ----------------------------------------------------------------------


@pytest.fixture(scope="module")
def real() -> CleanShiftTables:
    return clean(read_raw(RAW_DIR))


def test_real_data_is_clean_and_complete(real: CleanShiftTables) -> None:
    assert errors(real) == []
    assert (real.open_shifts.height, real.caregivers.height, real.patients.height) == (45, 140, 220)
    f = facts(real)
    assert f["  with no availability at all"] == 0  # every one of the 38 notes was understood
    assert real.schedule_week["is_open_shift"].sum() == 45
