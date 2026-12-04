"""Parsing the messy option-2 fields, and loading the real files."""

import datetime as dt

import polars as pl
import pytest

from shiftmatch.load import (
    DATA_DIR,
    WEEKDAYS,
    load,
    parse_availability_note,
    parse_certifications,
    parse_clock,
    parse_skills,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("pca; H.H.A.", {"PCA", "HHA"}),
        ("PCA, Home health aide", {"PCA", "HHA"}),
        ("p.c.a./h.h.a./cna", {"PCA", "HHA", "CNA"}),
        ("Personal care aide/C.N.A.", {"PCA", "CNA"}),
        (None, set()),
    ],
)
def test_skills_normalised(text: str | None, expected: set[str]) -> None:
    assert parse_skills(text) == expected


def test_unknown_skill_raises() -> None:
    with pytest.raises(ValueError, match="unknown skill"):
        parse_skills("nurse")


def test_certifications_both_date_formats() -> None:
    assert parse_certifications("Dementia care (exp 2027-12-20); Hoyer lift (exp 07/03/2027)") == {
        "Dementia care": dt.date(2027, 12, 20),
        "Hoyer lift": dt.date(2027, 7, 3),  # US month-first
    }


@pytest.mark.parametrize(
    ("text", "expected"),
    [("6am", dt.time(6)), ("3pm", dt.time(15)), ("12pm", dt.time(12)), ("19:15", dt.time(19, 15))],
)
def test_clock(text: str, expected: dt.time) -> None:
    assert parse_clock(text) == expected


def test_note_template_available() -> None:
    a = parse_availability_note("Available 08:00-16:00, not Mon, Fri")
    assert set(a.by_weekday) == {"Tue", "Wed", "Thu", "Sat", "Sun"}
    assert a.by_weekday["Tue"].start == dt.time(8)
    assert not a.text_first


def test_note_template_can_work() -> None:
    a = parse_availability_note("Can work 6am to 3pm. Off Thu and Fri and Sun")
    assert set(a.by_weekday) == {"Mon", "Tue", "Wed", "Sat"}
    assert a.by_weekday["Mon"].end == dt.time(15)
    assert set(parse_availability_note("Can work 3pm to 7pm. Off never").by_weekday) == set(
        WEEKDAYS
    )


def test_note_template_hours_text_first() -> None:
    a = parse_availability_note("No Tue/Fri. Hours 06:00 to 22:00, text me first")
    assert set(a.by_weekday) == {"Mon", "Wed", "Thu", "Sat", "Sun"}
    assert a.text_first
    assert len(parse_availability_note("Hours 08:00 to 16:00, text me first").by_weekday) == 7


def test_unknown_note_raises() -> None:
    with pytest.raises(ValueError, match="unparseable"):
        parse_availability_note("ask my sister")


def test_every_real_note_parses() -> None:
    notes = pl.read_csv(DATA_DIR / "caregivers.csv", infer_schema=False)["availability_notes"]
    parsed = [parse_availability_note(n) for n in notes.drop_nulls()]
    assert len(parsed) == 38


def test_real_data_loads() -> None:
    d = load()
    assert (len(d.caregivers), len(d.patients), len(d.open_shifts)) == (140, 220, 45)
    assert all(c.availability.source in ("form", "notes") for c in d.caregivers.values())
    # Open shifts are removed from the schedule: 814 visits - 45 called out.
    assert len(d.schedule) == 814 - 45
    assert not {s.shift_id for s in d.open_shifts} & {v.visit_id for v in d.schedule}
