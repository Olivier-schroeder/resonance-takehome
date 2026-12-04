"""Who may cover which open shift: the agency's hard rules, in plain code.

Output: one row per (shift, eligible caregiver), with the facts prediction needs.
Run: `uv run python -m shifts.eligibility` -> option2_open_shifts/clean/eligibility.csv
"""

import math
from typing import Any

import polars as pl

from shifts.clean import CLEAN_DIR, clean, read_raw

MAX_KM = 25.0
TRAVEL_KMH = 30.0
TRAVEL_BUFFER_MIN = 10.0
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
# HHA shifts need HHA or CNA. Assumption: PCA shifts can be covered by PCA, HHA or CNA.
QUALIFIED = {"HHA": ["HHA", "CNA"], "PCA": ["PCA", "HHA", "CNA"]}


def km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Straight-line (haversine) distance in km."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (
        math.sin((p2 - p1) / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    )
    return 2 * 6371 * math.asin(math.sqrt(a))


def travel_minutes(distance_km: float) -> float:
    return distance_km / TRAVEL_KMH * 60 + TRAVEL_BUFFER_MIN


def eligible(t: dict[str, pl.DataFrame]) -> pl.DataFrame:
    shifts, cgs, pts = t["open_shifts"], t["caregivers"], t["patients"]
    certs, avail, sched = t["caregiver_certifications"], t["availability"], t["schedule_week"]
    history = t["patient_caregiver_history"]
    patients = {p["patient_id"]: p for p in pts.iter_rows(named=True)}
    busy = sched.filter(~pl.col("is_open_shift"))
    hours = busy.group_by("caregiver_id").agg(
        ((pl.col("end_at") - pl.col("start_at")).dt.total_minutes().sum() / 60).alias("h")
    )
    week_hours = dict(hours.iter_rows())
    cert_exp = {(c, n): e for c, n, e in certs.iter_rows()}
    avail_map = {(c, d): (s, e) for c, d, s, e, _ in avail.iter_rows()}
    visits = dict(
        history.select(
            pl.concat_str("caregiver_id", "patient_id"), "visits_last_12_months"
        ).iter_rows()
    )

    rows = []
    for s in shifts.iter_rows(named=True):
        p = patients[s["patient_id"]]
        weekday = WEEKDAYS[s["date"].weekday()]
        shift_h = (s["end_at"] - s["start_at"]).total_seconds() / 3600
        for c in cgs.iter_rows(named=True):
            cid = c["caregiver_id"]
            if (
                c["agency_id"] != p["agency_id"]
                or c["status"] != "active"
                or cid == s["original_caregiver_id"]
                or not set(c["skills"]) & set(QUALIFIED[p["care_needs"]])
                or p["language"] not in c["languages"]
                or (p["gender_rule"] == "requires" and c["gender"] != p["gender_wanted"])
                or cid in p["blocked_caregivers"]
            ):
                continue
            # Every required certification valid on the day (expiry on the day counts as valid).
            if any(
                cert_exp.get((cid, n)) is None or cert_exp[(cid, n)] < s["date"]
                for n in p["required_certifications"]
            ):
                continue
            dist = km(c["home_lat"], c["home_lon"], p["home_lat"], p["home_lon"])
            if dist > MAX_KM:
                continue
            window = avail_map.get((cid, weekday))
            if window is None or not (window[0] <= s["start"] and s["end"] <= window[1]):
                continue
            if _clashes(busy, cid, s, p, patients):
                continue
            total_h = week_hours.get(cid, 0.0) + shift_h
            over = total_h > c["max_weekly_hours"]
            if over and not c["overtime_ok"]:
                continue
            rows.append(
                {
                    "shift_id": s["shift_id"],
                    "caregiver_id": cid,
                    "patient_id": s["patient_id"],
                    "date": s["date"],
                    "start": s["start"],
                    "end": s["end"],
                    "distance_km": round(dist, 1),
                    "week_hours_after": round(total_h, 2),
                    "needs_overtime_approval": over,
                    "matches_preferred_gender": p["gender_rule"] != "prefers"
                    or c["gender"] == p["gender_wanted"],
                    "visits_to_patient_12m": visits.get(cid + s["patient_id"], 0),
                    "has_car": c["has_car"],
                    "text_me_first": c["text_me_first"],
                }
            )
    out = pl.DataFrame(rows).sort("shift_id", "distance_km")
    return out.with_columns(pl.col("start", "end").dt.strftime("%H:%M"))


def _clashes(
    busy: pl.DataFrame,
    cid: str,
    s: dict[str, Any],
    p: dict[str, Any],
    patients: dict[str, dict[str, Any]],
) -> bool:
    """Another visit that day overlaps, or leaves too little travel time (30 km/h + 10 min)."""
    same_day = busy.filter((pl.col("caregiver_id") == cid) & (pl.col("date") == s["date"]))
    for v in same_day.iter_rows(named=True):
        o = patients[v["patient_id"]]
        gap = travel_minutes(km(o["home_lat"], o["home_lon"], p["home_lat"], p["home_lon"]))
        before = (s["start_at"] - v["end_at"]).total_seconds() / 60 >= gap
        after = (v["start_at"] - s["end_at"]).total_seconds() / 60 >= gap
        if not (before or after):
            return True
    return False


def main() -> None:
    c = clean(read_raw())
    tables = {
        n: getattr(c, n)
        for n in [
            "open_shifts",
            "caregivers",
            "patients",
            "caregiver_certifications",
            "availability",
            "schedule_week",
            "patient_caregiver_history",
        ]
    }
    out = eligible(tables)
    CLEAN_DIR.mkdir(parents=True, exist_ok=True)
    out.write_csv(CLEAN_DIR / "eligibility.csv")
    per_shift = (
        c.open_shifts.select("shift_id")
        .join(out.group_by("shift_id").len(), on="shift_id", how="left")
        .fill_null(0)
    )
    none = per_shift.filter(pl.col("len") == 0)["shift_id"].to_list()
    print(f"{out.height} eligible (shift, caregiver) pairs for {c.open_shifts.height} shifts.")
    print(f"Shifts with nobody eligible ({len(none)}): {', '.join(none) or '-'}")


if __name__ == "__main__":
    main()
