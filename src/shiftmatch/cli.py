"""Command line: rank one visit, or every open shift into a CSV for the scheduler.

uv run shiftmatch rank P00026 2026-11-30 07:00 10:30
uv run shiftmatch open-shifts --out reports/open_shift_rankings.csv
"""

from pathlib import Path

import polars as pl
import typer

from shiftmatch.load import at, load
from shiftmatch.pipeline import rank_all
from shiftmatch.rank import Ranking, rank_caregivers

app = typer.Typer(add_completion=False, no_args_is_help=True)


def show(ranking: Ranking, top: int) -> None:
    for i, c in enumerate(ranking.candidates[:top], 1):
        flags = f"  [{', '.join(c.flags)}]" if c.flags else ""
        typer.echo(
            f"  {i}. {c.caregiver_id} {c.name:<20} {c.score:5.1f}  "
            f"{c.distance_km:4.1f} km  {c.visits_together:2d} visits together{flags}"
        )
    if not ranking.candidates:
        typer.echo("  nobody suitable. Near misses (fail one rule):")
        for e in ranking.near_misses()[:top]:
            typer.echo(f"    {e.caregiver_id}: {e.reasons[0]}")


@app.command()
def rank(
    patient_id: str,
    date: str,
    start: str,
    end: str,
    lat: float | None = None,
    lon: float | None = None,
    exclude: list[str] = typer.Option([], help="Caregiver IDs to leave out"),
    top: int = 10,
) -> None:
    """Rank caregivers for one visit (location defaults to the patient's home)."""
    location = (lat, lon) if lat is not None and lon is not None else None
    ranking = rank_caregivers(
        load(), patient_id, at(date, start), at(date, end), location, frozenset(exclude)
    )
    typer.echo(f"{patient_id} {date} {start}-{end}: {len(ranking.candidates)} candidates")
    show(ranking, top)


@app.command("open-shifts")
def open_shifts(
    out: Path = Path("reports/open_shift_rankings.csv"),
    top: int = 5,
) -> None:
    """Rank every open shift (shifts.eligibility filters, shiftmatch scores) into a CSV."""
    results = rank_all()
    rows: list[dict[str, object]] = []
    unfilled = []
    for shift, ranking in results:
        if ranking.disagreements:
            typer.echo(f"  WARNING: eligibility rules disagree on {ranking.disagreements}")
        typer.echo(
            f"{shift.shift_id} {shift.patient_id} {shift.start:%a %H:%M}-{shift.end:%H:%M}: "
            f"{len(ranking.candidates)} candidates"
        )
        show(ranking, top)
        base = {
            "shift_id": shift.shift_id,
            "patient_id": shift.patient_id,
            "date": shift.start.date(),
            "start": f"{shift.start:%H:%M}",
            "end": f"{shift.end:%H:%M}",
        }
        if not ranking.candidates:
            unfilled.append(shift.shift_id)
            misses = "; ".join(f"{e.caregiver_id}: {e.reasons[0]}" for e in ranking.near_misses())
            rows.append({**base, "note": f"nobody suitable; near misses: {misses or 'none'}"})
        for i, c in enumerate(ranking.candidates, 1):
            rows.append(
                {
                    **base,
                    "rank": i,
                    "caregiver_id": c.caregiver_id,
                    "score": c.score,
                    **c.parts,
                    "distance_km": c.distance_km,
                    "visits_together": c.visits_together,
                    "flags": ";".join(c.flags),
                }
            )
    out.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows, infer_schema_length=None).write_csv(out)
    covered = len(results) - len(unfilled)
    typer.echo(f"\n{covered}/{len(results)} open shifts have at least one candidate.")
    if unfilled:
        typer.echo(f"No one suitable: {', '.join(unfilled)}")
    typer.echo(f"Wrote {out}")


if __name__ == "__main__":
    app()
